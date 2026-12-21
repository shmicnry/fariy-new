from __future__ import annotations
import asyncio
import base64
import binascii
import hashlib
import json
import logging
import re
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
import os
import secrets
from pathlib import Path
from urllib.parse import quote
from typing import Literal
from fastapi import FastAPI, Depends, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict, field_validator, model_validator
from sqlalchemy import select, text as sql_text
from .store import Store, Event, Record, now, view
from .service import fail
from .browser_read import Visit
from .memories import MemoryService
from .cognition import accessible_memories, current_balance_question, explicit_recall
from .practice import practice_mode, record_feedback
from .pet_state import read_pet_state
from .device_location import DeviceLocation, asks_current_position, location_answer
from .persona import read_persona
from .conversation_affect import conversation_tone
from .cognition_snapshot import CognitionSnapshot, cognition_snapshot
from .devices import DeviceService
from .model_settings import ModelSettings, ModelConfig
from .models import ModelRouter
from .learning import LearningService
from .knowledge import KnowledgeService
from .assessments import (
    AssessmentService,
    DraftApproval,
    DraftInput,
    DraftReject,
    QuizInput,
    RunInput,
)
from .mobile_files import register_mobile_files
from .mobile_attachments import direct_attachment_reply, turn_attachment, withdraw_file_evidence
from .turn_cognition import attend
from . import grounding
from . import chat_cards, chat_douyin, chat_reminder_list, chat_schedule, dynamic_cards, todo_groups, todo_intent, todo_review
from .card_intent import personal_todo
from .card_feedback import feedback
from .chat_reminders import finish_chat_reminder, reminder_gap, reminder_input, unparsed_wake_request, wake_gap
from . import chat_voice, expression as feedback_text
from .call_intents import call_phrase
from .link_fetch import fetch_text, validate_url
from .mac_bridge import MacBridge
from .skills import SkillGrantInput, SkillInvokeInput, SkillService
from .autonomy import AutonomyService
from .evolution import EvolutionService, ExperimentInput
from . import action_check, growth, growth_chat, growth_api, language_dialogue, read_tools
from .worker import read_status
from .maintenance import health_status as backup_health_status
from . import resource_tools, live_senses, embodiment, awareness, capability_center, chat_capabilities, chat_search, initiative, storage_layout, web_search
from .weather import CityForecasts
from .voice import SpeechInput, TranscriptionInput, VoiceService
from .semantic import SemanticService
from .duplex import DuplexRuntime, DuplexSession, valid_camera_jpeg
from .mobile_duplex import MobileCalls
from .mobile_stream import MobileTurnStreams
from .mobile_status import register_mobile_status, video_room
from .web_login import COOKIE, WebLogin, matching_origin
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response


# Interactive generation uses lexical recall when the optional embedding model is cold.
CHAT_RECALL_TIMEOUT = 2.0
EXPLICIT_RECALL_TIMEOUT = 8.0


def _language_context(text, hint, entries):
    """Only an exact, ordinary alias in a standalone definition can name the answer."""
    from . import language_profile

    terms = language_dialogue.terms
    heard, correct = hint
    phrase = terms.normalize(call_phrase(text))
    # subject() can also extract a quoted title from a longer instruction.
    if (not phrase.endswith(("是什么意思", "的含义", "是什么")) or not phrase.isalpha()
            or terms.subject(phrase) != heard):
        return {"language_hint": hint}
    # Confirming a private name is not an invitation to volunteer it in a definition.
    domain = terms.domain_for(phrase)
    if (language_profile._needs_review(heard, correct, domain) or terms.CONTROL.search(phrase)
            or terms.CONTROL.search(terms.normalize(correct)) or initiative.SENSITIVE.search(phrase)):
        return {}
    confirmed = domain == "general" and any(
        entry["domain"] == "general" and entry["status"] == "active" and entry["confirmations"] > 0
        and terms.normalize(entry["heard"]) == heard and entry["correct"] == correct
        for entry in entries
    )
    return {"language_hint": hint, "language_definition": confirmed}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Text(Strict):
    text: str = Field(min_length=1, max_length=16000)


class PublicSearch(Strict):
    query: str = Field(min_length=1, max_length=500)


class TurnInput(Text):
    device_location: DeviceLocation | None = None
    retry_of: str | None = Field(default=None, min_length=1, max_length=64)
    session_id: str | None = Field(default=None, max_length=64)
    media_type: Literal["text", "image", "video", "audio", "file"] = "text"
    media_ref: str | None = Field(default=None, max_length=2000)
    asr_text: str | None = Field(default=None, max_length=16000)

    routing: Literal["auto", "local_only", "cloud_assist"] = "auto"


class CallFrame(Text):
    session_id: str = Field(min_length=1, max_length=64)
    jpeg: str = Field(min_length=1, max_length=400_000)


class PracticeFeedback(Strict):
    outcome: Literal["encouraging", "mocking"]


class ReceiptInput(Strict):
    status: Literal["received", "unverified"]


class ReceiptProcessing(Strict):
    status: Literal["pending", "processed", "failed", "interrupted", "unverified"]
    understanding_verified: Literal[False]


class ReceiptMemoryCounts(Strict):
    pending_review: int = Field(ge=0)
    confirmed: int = Field(ge=0)
    rejected: int = Field(ge=0)
    unavailable: int = Field(ge=0)


class ReceiptMemory(Strict):
    status: Literal["not_written", "pending_review", "confirmed", "rejected", "unavailable", "mixed"]
    counts: ReceiptMemoryCounts


class ReceiptExecution(Strict):
    status: Literal["no_receipt", "reminder_created", "reminder_rescheduled", "reminder_cancelled",
                    "todo_created", "todo_rescheduled", "todo_cancelled",
                    "note_created", "anniversary_created", "approval_proposed",
                    "todo_completed", "todo_updated", "reminder_completed", "anniversary_acknowledged"]


class TurnReceipt(Strict):
    turn_id: str
    input: ReceiptInput
    processing: ReceiptProcessing
    memory: ReceiptMemory
    execution: ReceiptExecution


class MemoryProposal(Text):
    source_id: str = Field(min_length=1, max_length=100)


class MemoryReview(Strict):
    revision: int = Field(ge=1)
    decision: Literal["approve", "reject"]
    subject: Literal["owner", "assistant", "other", "unspecified"] | None = None


class MemoryCorrection(Text):
    subject: Literal["owner", "assistant", "other", "unspecified"] | None = None
    revision: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=1000)


class Memory(Text):
    source_ids: list[str] = Field(min_length=1, max_length=8)


class Material(Text):
    title: str = Field(min_length=1, max_length=160)


class FileMaterial(Strict):
    filename: str = Field(min_length=1, max_length=160)
    content_base64: str = Field(min_length=1, max_length=1400000)


class Practice(Strict):
    revision: int = Field(ge=1)
    answer: str = Field(min_length=1, max_length=8000)
    evidence: str = Field(min_length=1, max_length=4000)


class LinkInput(Strict):
    url: str = Field(min_length=1, max_length=2000)
    title: str = Field(min_length=1, max_length=160)


class SourceReview(Strict):
    revision: int = Field(ge=1)
    rating: Literal["unreviewed", "primary", "corroborated", "disputed", "rejected"]
    reason: str = Field(min_length=1, max_length=2000)
    expires_at: str | None = None


class SourceRefresh(Strict):
    revision: int = Field(ge=1)


class WorldClaim(Strict):
    subject: str = Field(min_length=1, max_length=160)
    predicate: str = Field(min_length=1, max_length=160)
    value: str = Field(min_length=1, max_length=2000)
    source_id: str = Field(min_length=1, max_length=100)
    quote: str = Field(min_length=1, max_length=4000)
    instance: str | None = Field(default=None, min_length=1, max_length=120)
    valid_from: str | None = Field(default=None, max_length=48)
    valid_to: str | None = Field(default=None, max_length=48)
    basis: Literal["statement", "observation", "inference", "prediction"] = "statement"


class PracticeGrade(Strict):
    revision: int = Field(ge=1)
    score: int = Field(ge=0, le=5, strict=True)
    feedback: str = Field(min_length=1, max_length=2000)


class DynamicCardFeedback(Strict):
    action: Literal["save", "compact", "expanded", "auto", "undo", "optimize"]
    revision: int = Field(ge=0, strict=True)


class CardStyleReceipt(Strict):
    message: str
    revision: int


class Card(Text):
    title: str = Field(min_length=1, max_length=160)
    subtype: Literal["note", "todo", "reminder", "anniversary"] = "note"
    remind_at: str | None = Field(default=None, max_length=64)
    repeat_yearly: bool = Field(default=False, strict=True)
    timezone: str | None = Field(default=None, min_length=1, max_length=128)
    template_id: str | None = Field(default=None, max_length=100)
    template_revision: int | None = Field(default=None, ge=1)


class TodoReference(Strict):
    id: str = Field(min_length=1, max_length=100)
    revision: int = Field(ge=1, strict=True)


class SnoozeTodoGroup(Strict):
    items: list[TodoReference] = Field(min_length=1, max_length=todo_groups.LIMIT)
    minutes: int = Field(ge=1, le=1440, strict=True)


class CardResponse(Strict):
    revision: int = Field(ge=1, strict=True)
    action: Literal["complete", "snooze", "cancel", "acknowledge"]
    minutes: int | None = Field(default=None, ge=1, le=1440, strict=True)


class CardTemplate(Strict):
    title: str = Field(min_length=1, max_length=160)
    subtype: Literal["note", "todo", "reminder", "anniversary", "approval"]
    field_labels: list[str] = Field(min_length=1, max_length=6)
    enabled: bool = True

    @field_validator("field_labels")
    @classmethod
    def validate_field_labels(cls, labels):
        clean = [label.strip() for label in labels]
        if any(not label or len(label) > 60 for label in clean) or len(set(clean)) != len(clean):
            raise ValueError("invalid_card_template_fields")
        return clean


class CardTemplateUpdate(CardTemplate):
    revision: int = Field(ge=1)


class ApprovalRequest(Material):
    template_id: str | None = Field(default=None, max_length=100)
    template_revision: int | None = Field(default=None, ge=1)


class Assessment(Strict):
    revision: int = Field(ge=1)
    passed: bool
    evidence: str = Field(min_length=1, max_length=4000)


class Config(Strict):
    revision: int = Field(ge=0)
    daily_minutes: int = Field(default=45, ge=0, le=240)
    pet_enabled: bool = False
    pet_skin: Literal["builtin", "live2d", "vrm"] = "builtin"
    pet_model_url: str = Field(default="", max_length=2000)
    mac_execute: bool = False
    mac_installed_apps: bool = Field(False, strict=True)
    mac_file_write: bool = False
    autonomous_paid: bool = False
    mac_allowed_apps: list[str] = Field(default_factory=list, max_length=16)
    mac_allowed_paths: list[str] = Field(default_factory=list, max_length=16)
    autonomy_enabled: bool = False
    autonomy_daily_minutes: int = Field(default=30, ge=0, le=240)
    autonomy_daily_items: int = Field(default=10, ge=0, le=100)
    autonomy_topic_enabled: bool = False
    autonomy_topics: list[str] = Field(default_factory=list, max_length=20)
    source_refresh_enabled: bool = False
    source_refresh_interval_hours: int = Field(default=24, ge=1, le=168)
    source_refresh_daily_limit: int = Field(default=5, ge=0, le=50)
    source_allowed_hosts: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("mac_allowed_apps")
    @classmethod
    def valid_app_allowlist(cls, value):
        cleaned = []
        for item in value:
            item = item.strip()
            if (
                not item
                or len(item) > 500
                or any(ord(character) < 32 or ord(character) == 127 for character in item)
            ):
                raise ValueError("invalid_allowed_application")
            if item not in cleaned:
                cleaned.append(item)
        return cleaned

    @field_validator("mac_allowed_paths")
    @classmethod
    def valid_path_allowlist(cls, value):
        cleaned = []
        for item in value:
            item = item.strip()
            if (
                not item
                or len(item) > 2000
                or any(ord(character) < 32 or ord(character) == 127 for character in item)
                or not Path(item).is_absolute()
            ):
                raise ValueError("allowed_paths_must_be_absolute")
            if item not in cleaned:
                cleaned.append(item)
        return cleaned

    @field_validator("autonomy_topics")
    @classmethod
    def valid_autonomy_topics(cls, value):
        cleaned = []
        for item in value:
            item = item.strip()
            if (
                not item
                or len(item) > 120
                or any(ord(character) < 32 or ord(character) == 127 for character in item)
            ):
                raise ValueError("invalid_autonomy_topic")
            if item not in cleaned:
                cleaned.append(item)
        return cleaned

    @field_validator("pet_model_url")
    @classmethod
    def valid_pet_model_url(cls, value):
        value = value.strip()
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError("invalid_pet_model_url")
        if value and not value.startswith("https://"):
            raise ValueError("pet_model_url_must_be_https")
        return value

    @model_validator(mode="after")
    def pet_skin_requires_model(self):
        if self.pet_skin != "builtin" and not self.pet_model_url:
            raise ValueError("pet_skin_requires_model_url")
        return self

    @field_validator("source_allowed_hosts")
    @classmethod
    def valid_source_hosts(cls, value):
        cleaned = []
        for item in value:
            item = item.strip().casefold()
            wildcard = item.startswith("*.")
            host = item[2:] if wildcard else item
            if (
                not host
                or len(host) > 253
                or any(
                    character not in "abcdefghijklmnopqrstuvwxyz0123456789.-"
                    for character in host
                )
                or host.startswith(".")
                or host.endswith(".")
                or ".." in host
            ):
                raise ValueError("invalid_source_allowed_host")
            normalized = ("*." if wildcard else "") + host
            if normalized not in cleaned:
                cleaned.append(normalized)
        return cleaned


class CandidateChoice(Strict):
    revision: int = Field(ge=1)


class GoalCompletion(CandidateChoice):
    summary: str = Field(min_length=1, max_length=8000)


class EvolutionApproval(Strict):
    candidate: str = Field(min_length=1, max_length=80)


class Choice(Strict):
    revision: int = Field(ge=1)
    action_digest: str
    choice: Literal["allow_once", "reject"]


class DevicePair(Strict):
    name: str = Field(min_length=1, max_length=64)


def create_app(url=None, token=None, transport=None, secrets_dir=None):
    database_url = url or os.getenv("FAIRY_DATABASE_URL")
    if not database_url:
        raise RuntimeError("database_url_required")
    db = Store(database_url)
    embodiment.bind(db)
    service = MemoryService(db)
    devices = DeviceService(db, service)
    model_settings = ModelSettings(db, secrets_dir=secrets_dir)
    router = ModelRouter(service, model_settings, transport=transport)
    semantic = SemanticService(db, model_settings, transport=transport)
    skill_service = SkillService(db)
    skill_service.semantic = semantic
    mac_bridge = MacBridge(service)
    autonomy = AutonomyService(db)
    evolution = EvolutionService(db)
    from .home import HomeService
    from . import briefings, home_chat, market_history, outlook, task_plan, v18_brief
    home = HomeService(db, semantic=semantic)
    db.sync_home_views = lambda: home.storage.sync(db)
    voice = VoiceService()
    streams = MobileTurnStreams()
    forecasts = CityForecasts(transport)

    @asynccontextmanager
    async def lifespan(app):
        from .handover import serving
        if db.standby:
            yield
            return
        with serving(db):
            async with running():
                yield

    @asynccontextmanager
    async def running():
        async def start():
            try:
                await asyncio.to_thread(voice.warm_up)
            except Exception as exc:
                logging.getLogger("uvicorn.error").warning("Local voice warm-up failed: %s", type(exc).__name__)

        warmup = asyncio.create_task(start())
        agent_loop = asyncio.create_task(workbench.run(service))
        try:
            yield
        finally:
            warmup.cancel()
            agent_loop.cancel()
            await asyncio.gather(warmup, agent_loop, return_exceptions=True)
            mobile_calls.close()
            await streams.shutdown()

    app = FastAPI(title="Fairy Core", version="0.3.0", lifespan=lifespan)
    app.state.db = db
    app.state.service = service
    app.state.read_tools = service.read_tools = read_tools.Registry()
    app.state.devices = devices
    app.state.model_settings = model_settings
    app.state.router = router
    app.state.skills = skill_service
    app.state.mac_bridge = mac_bridge
    app.state.autonomy = autonomy
    app.state.evolution = evolution
    app.state.voice = voice
    app.state.home = home
    service.home = home
    from . import resource_plan
    resource_plan.register(service.read_tools, home)
    app.state.semantic = semantic

    async def recall_memories(q, *, lookup=False, timeout=None):
        """Semantic rerank over eligible memories; lexical recall remains the honest fallback."""
        candidates = service.recall_candidates(q, lookup=lookup)
        try:
            async with asyncio.timeout(timeout):
                reranked = await semantic.rerank(
                    q, [{"id": c["id"], "text": c["text"]} for c in candidates]
                )
        except TimeoutError:
            reranked = None
        if reranked is None:
            return service.recall(q)
        semantic_by_id = {
            item["id"]: item["semantic_relevance"] for item in reranked
        }
        results = []
        for c in candidates:
            sem = semantic_by_id.get(c["id"])
            if sem is None:
                continue
            blended = round(
                c["lexical_relevance"] * 0.55 + max(0.0, sem - 0.35) * 0.45, 6
            )
            if c["lexical_relevance"] >= 0.25 or sem >= 0.68:
                results.append(
                    dict(c, relevance=blended, semantic_relevance=sem)
                )
        results.sort(key=lambda r: (-r["relevance"], r["id"]))
        return {
            "results": results[:12],
            "reason": "matched" if results else "no_match_not_proof_of_absence",
            "degraded": False,
            "retrieval_mode": "ollama_semantic_rerank_with_local_character_fallback",
            "semantic_available": True,
        }
    def chat_actions(owner, *, verify=False):
        speech = voice.status()
        calling = bool(speech.get("local_asr") and speech.get("local_tts"))
        actions = chat_capabilities.available_actions(
            owner=owner, voice=owner and speech["local_tts"], voice_call=calling,
            video_call=calling or bool(video_room()), search=bool(web_search.search_url()),
            reviewed_memory=owner and model_settings.runtime()["memory_mode"] == "review",
            study=owner and initiative.preferences(db)["reflection_enabled"],
        )
        if not owner:
            return actions
        ready = worker_summary(app.state.worker_state_dir)["status"] == "running"
        snapshot = capability_center.snapshot(db, actions, worker_ready=ready)
        if verify and not db.standby:
            capability_center.check_desktop(snapshot, mac_bridge.status)
        snapshot.checks["speech"] = [
            label + ("就绪" if speech.get(key) else "未就绪")
            for key, label in (("local_asr", "语音识别"), ("local_tts", "语音合成"))
        ]
        return service.read_tools.describe(snapshot, active=not db.standby)

    async def run_turn(text, key, routing="auto", preview=None, *, owner_chat=False, timezone_name=None, device_location=None, camera_image=None, perception_channel=None, call_followup_id=None, language_hint=None, **metadata):
        location_body = device_location.model_dump(mode="json", exclude_none=True) if device_location else None
        if camera_image is not None:
            perception_channel = "camera"
        elif device_location is not None:
            perception_channel = "location"
        instruction = None
        if (owner_chat and not metadata.get("call_only") and not device_location and not camera_image
                and metadata.get("media_type", "text") in ("text", "audio") and not metadata.get("media_ref")):
            instruction = await asyncio.to_thread(language_dialogue.instruction, text)
        r = service.start_turn(text, key, routing, device_location=location_body, owner_chat=owner_chat,
                               private_language=instruction is not None,
                               perception_channel=perception_channel, streamed=preview is not None, **metadata)
        if r.pop("_replayed", False) or r["status"] != "pending":
            with db.sessions() as s:
                return view(service.get(s, r["id"]))
        if r.get("session_id"):
            metadata["session_id"] = r["session_id"]
        if read_tools.offline(read_tools.call_phrase(text)):
            routing = "local_only"
            if notice := read_tools.local_constraint(text):
                return service.finish_turn(r["id"], text=notice, metadata={"provider": "local_policy", "cloud_used": False})
        if instruction is not None:
            def finish_language():
                try:
                    reply = language_dialogue.manage(db, instruction)
                except Exception:
                    reply = "暂时无法核实这条纠正，请在识海里查看。"
                return service.finish_turn(r["id"], text=reply, metadata={"provider": "language", "cloud_used": False})

            # A disconnected stream cannot abandon a pending turn after the preference is saved.
            return await asyncio.shield(asyncio.to_thread(finish_language))
        if (owner_chat and not camera_image and not device_location and not language_hint
                and not metadata.get("media_ref") and metadata.get("media_type","text") in ("text","audio")):
            try:
                if answer := grounding.inspect_turn(service,r,text,timezone_name,router):
                    return answer
                if answer := grounding.permission(service,r,text):
                    return answer
                if answer := await grounding.conditions(service,r,text,forecasts):
                    return answer
            except HTTPException:
                raise
            except asyncio.CancelledError:
                service.finish_turn(r["id"], error="request_cancelled")
                raise
            except Exception:
                return service.finish_turn(r["id"], error="grounding_unavailable")
        call_followup = None
        if call_followup_id and owner_chat and metadata.get("call_only"):
            call_followup = initiative.call_followup_context(db, call_followup_id, metadata.get("session_id") or "legacy")
        question = chat_voice.voice_answer_question(text) if (owner_chat and not metadata.get("call_only")
                   and metadata.get("media_type", "text") in ("audio", "text")) else None
        if camera_image is not None and owner_chat and routing == "local_only":
            try:
                context, snapshot = service.model_context(text, recalled=[], session_id=metadata.get("session_id"))
                context["attachment"] = {"format": "camera", "name": "当前摄像头画面", "image": camera_image}
                decision = attend(service, r, text, context, snapshot, conversational=False)
                if call_followup:
                    entry, refs = call_followup
                    context["entries"].append(entry)
                    snapshot.update(refs)
                result = await router.answer(r, text, routing, context, snapshot)
                return service.finish_turn(r["id"], text=result.reply, error=result.error,
                                           metadata=result.route, snapshot=snapshot, cognition=decision)
            except asyncio.CancelledError:
                service.finish_turn(r["id"], error="request_cancelled")
                raise
            except Exception:
                return service.finish_turn(r["id"], error="camera_analysis_failed")
        if owner_chat and not camera_image and not question and not device_location and not metadata.get("media_ref"):
            from . import continuity
            from . import agent_context
            if handled := workbench.scheduled(service, r, text, timezone_name):
                return handled
            if handled := agent_context.inspect(service, r, text):
                return handled
            if handled := continuity.handle(service, r, text):
                return handled
        if owner_chat and not camera_image and not question and not metadata.get("call_only"):
            if not device_location and (handled := await resource_tools.handle(service, r, text, file_root)):
                return handled
            if not metadata.get("media_ref") and not device_location:
                from . import bookstore
                if handled := bookstore.compare(service, r, text):
                    return handled
                if handled := await embodiment.answer(service, r, text, current_body, lambda: chat_actions(True)):
                    return handled
            try:
                combined = v18_brief.handle(service, r, text, device_location)
            except HTTPException:
                raise
            except Exception as exc:
                logging.getLogger(__name__).warning("Briefing verification failed: %s", type(exc).__name__)
                return service.finish_turn(r["id"], error="briefing_unavailable")
            if combined is not None:
                return combined
        reviewed = None
        if (owner_chat and not camera_image and (not metadata.get("call_only") or awareness.capability_list(text)) and
                metadata.get("media_type", "text") in ("text", "audio")):
            try:
                if (not device_location and not question and not metadata.get("call_only") and not metadata.get("media_ref")
                        and awareness.is_challenge(text)):
                    if checked := await service.read_tools.review(service, r):
                        return checked
                reviewed = await asyncio.to_thread(
                    awareness.followup, service, r, question or text, device_location,
                    lambda: chat_actions(True, verify=True),
                )
            except HTTPException:
                raise
            except Exception as exc:
                logging.getLogger(__name__).warning("Capability verification failed: %s", type(exc).__name__)
                return service.finish_turn(r["id"], error="capability_check_unavailable")
        if reviewed is not None:
            finished = reviewed
        elif device_location is not None and owner_chat:
            try:
                reply, route = await location_answer(device_location, question or text, forecasts)
                finished = service.finish_turn(r["id"], text=reply, metadata=route)
            except asyncio.CancelledError:
                service.finish_turn(r["id"], error="request_cancelled")
                raise
            except Exception:
                return service.finish_turn(r["id"], error="location_unavailable")
        else:
            finished = await reply_to_turn(
                r, question or text, routing, preview, owner_chat, timezone_name, metadata,
                live_audio=owner_chat and metadata.get("call_only", False) and perception_channel == "audio",
                in_duplex=perception_channel is not None,
                call_followup=call_followup, language_hint=language_hint,
            )
        route = finished.get("model_route") or {}
        if route.get("provider") in ("home", "cards", "reminders"):
            return finished  # No extra audio copy of private quotes or activity receipts.
        if ("reply_media_ref" in route or "voice_error" in route
                or finished["status"] != "completed" or not finished.get("reply")):
            return finished
        if not question and not (
            owner_chat and not metadata.get("call_only") and not finished.get("reminder")
            and metadata.get("media_type", "text") in ("text", "audio")
            and chat_voice.choose_voice(text, finished["reply"], route) and voice.status()["local_tts"]
        ):
            return finished
        # Speak the committed answer, including any source validation or action receipt.
        _, route = await chat_voice.render_voice_answer(finished["reply"], r["id"], voice, file_root)
        media_ref = route.get("reply_media_ref")
        try:
            updated = chat_voice.attach_voice_receipt(service, finished, route)
        except Exception:
            if media_ref:
                chat_voice.discard_chat_voice(file_root, media_ref)
            raise
        if media_ref and (updated.get("model_route") or {}).get("reply_media_ref") != media_ref:
            chat_voice.discard_chat_voice(file_root, media_ref)
        return updated

    async def reply_to_turn(r, text, routing, preview, owner_chat, timezone_name, metadata, *, live_audio=False,
                            call_followup=None, in_duplex=False, language_hint=None):
        def local(provider, reply, **kwargs):
            return service.finish_turn(r["id"], text=reply, metadata={"provider": provider, "cloud_used": False}, **kwargs)

        snapshot = {}
        attachment_route = {}
        tone = None
        includes_contact = False
        try:
            media_type = metadata.get("media_type", "text")
            conversational = media_type in ("text", "audio")
            dialogue = owner_chat and conversational
            in_call = bool(metadata.get("call_only"))
            plain_text = media_type == "text" and not in_call and not metadata.get("media_ref")
            if in_duplex and owner_chat:
                from . import desktop_chat

                if (desktop_chat.parse(text) or
                        home_chat.COMMANDS.get(text.strip().rstrip("。！？?!")) in ("music", "video", "douyin")):
                    return local("home", "这次没有执行桌面操作。请使用完整语音接管，或在普通聊天里提交 Mac 任务。")
            if live_audio and chat_capabilities.checks_call_audio(text):
                return local("reflex", "听得见，我在。", focus="确认通话声音")
            reminder_text = reminder_input(text, spoken=media_type == "audio") if dialogue else text
            if live_audio and dialogue and r.get("reminder_scope"):
                if plan := chat_schedule.call_plan(service, r, reminder_text, timezone_name):
                    return plan
            if dialogue and not in_call:
                if "desktop_command_revision" in r:
                    return service.finish_turn(r["id"], desktop_command=True)
                if plain_text:
                    if content := dynamic_cards.literal(text):
                        return local("card_layout", content)
                    if action := dynamic_cards.command(text.strip().rstrip("。！!")):
                        return service.finish_turn(r["id"], card_style=action)
                    if "卡片" in text or len(text) <= 32:
                        if formatted := dynamic_cards.reformat(service, r, text):
                            return formatted
                # Literal note contents may themselves contain links or other commands.
                if saved := chat_cards.answer_if_requested(service, {**r, "text": reminder_text}, timezone_name):
                    return saved
                if reply := feedback(reminder_text, timezone_name):
                    response = service.finish_turn(r["id"], card_feedback=reply)
                    if response is not None:
                        return response
                if plain_text:
                    words = text.strip().rstrip("。！!")
                    if words in ("本机能跑什么模型", "本机能跑哪些模型", "本地模型选型"):
                        from .model_fit import recommend

                        return local("home", await asyncio.to_thread(recommend))
                    if stats := market_history.answer(text):
                        return local("home", stats)
                    if chat_capabilities.feature_inquiry(words) == "briefings":
                        return local("capabilities", chat_actions(True)["briefings"])
                    if briefings.matches(words) or briefings.continuation(service, r, words):
                        return service.finish_turn(r["id"], briefing=True,
                                                   metadata={"provider": "home", "cloud_used": False})
                    if continued := task_plan.continue_note(service, r, words):
                        return continued
                reminder_text = personal_todo(reminder_text) or reminder_text
                if tasks := todo_intent.answer_if_requested(service, r, reminder_text, timezone_name):
                    return tasks
                if answer := growth_chat.growth_answer(db, reminder_text):
                    return service.finish_turn(r["id"], text=answer, metadata={"provider": "capabilities"})
                for handle in (growth_chat.try_rule, chat_schedule.answer_if_requested):
                    if result := handle(service, r, reminder_text, timezone_name):
                        return result
            feature = None
            if conversational and not metadata.get("media_ref") and not language_hint and text == r["text"]:
                feature = service.read_tools.inquiry(read_tools.call_phrase(text)) if owner_chat else None
                if not feature and (measurement := await service.read_tools.local_read(service, r, router)):
                    return measurement
            if conversational and not feature:
                feature = chat_capabilities.feature_inquiry(reminder_text)
            if feature == "initiative" and owner_chat:
                return service.finish_turn(r["id"], text=chat_actions(True)["initiative"],
                                           metadata={"provider": "capabilities", "cloud_used": False,
                                                     "contact_status": True})
            if feature and owner_chat:
                actions = await asyncio.to_thread(chat_actions, owner_chat, verify=feature == "desktop")
                if feature in ("singing", "singing_study"):
                    reply = chat_capabilities.singing_answer(
                        "voice" in actions, study="learning" in actions, learning_question=feature == "singing_study",
                    )
                else:
                    reply = capability_center.answer(actions, feature)
                return service.finish_turn(r["id"], text=reply,
                                           metadata={"provider": "capabilities"})
            if conversational and chat_capabilities.asking_for_overview(text):
                actions = await asyncio.to_thread(chat_actions, owner_chat, verify=True)
                reply = "你可以这样用我：\n\n" + "\n\n".join(actions.values())
                return service.finish_turn(r["id"], text=reply, metadata={"provider": "capabilities",
                                                                         "contact_status": owner_chat})
            if dialogue:
                if answer := await asyncio.to_thread(outlook.answer, db, text):
                    return local("home", answer)
                if plain_text:
                    post = await chat_douyin.chat_reply(text, db, router)
                    if post is not None:
                        reply, route = post
                        return service.finish_turn(r["id"], text=reply, metadata=route)
                    home_reply = await asyncio.to_thread(home_chat.answer, home, text, r["id"])
                    if home_reply is not None:
                        reply, refs = home_reply
                        return local("home", reply, snapshot=refs)
                if asks_current_position(text):
                    return local("iphone_location", feedback_text.POSITION)
                if review := todo_review.answer_if_requested(service, reminder_text, timezone_name, r.get("session_id")):
                    reply, sources = review
                    return local("reminders", reply, snapshot=sources)
                if schedule := chat_reminder_list.answer_if_requested(service, reminder_text, timezone_name):
                    reply, sources, group = schedule
                    return local("reminders", reply, snapshot=sources, reminder=group)
                if reminder := finish_chat_reminder(service, {**r, "text": reminder_text}, timezone_name=timezone_name):
                    return reminder
                if not in_call and growth_chat.unresolved(reminder_text):
                    return local("reminders", reminder_gap(reminder_text), reminder={"state": "needs_clarification"},
                                 growth_issue="unparsed_schedule")
                if unparsed_wake_request(reminder_text):
                    return local("reminders", wake_gap(reminder_text))
                study_topic = initiative.requested_study(text)
                if study_topic is not None:
                    return service.finish_turn(r["id"], metadata={"provider": "learning", "cloud_used": False},
                                               study_topic=study_topic)
                spoken = None if in_call else await chat_voice.chat_voice_reply(
                    text, r["id"], voice, file_root, preview)
                if spoken is not None:
                    reply, route = spoken
                    media_ref = route.get("reply_media_ref")
                    try:
                        finished = service.finish_turn(r["id"], text=reply, metadata=route)
                    except Exception:
                        if media_ref:
                            chat_voice.discard_chat_voice(file_root, media_ref)
                        raise
                    if media_ref and finished["status"] != "completed":
                        chat_voice.discard_chat_voice(file_root, media_ref)
                    return finished
            attachment = await asyncio.to_thread(
                turn_attachment, db, file_root, text, r, metadata, owner_chat
            )
            if attachment is not None:
                snapshot.update(attachment.pop("_source_revisions", {}))
                attachment_route = attachment.pop("_source_route", {})
                reply = direct_attachment_reply(text, attachment)
                if reply is not None:
                    return service.finish_turn(r["id"], text=reply, snapshot=snapshot,
                                               metadata={"provider": "local_file", "cloud_used": False, **attachment_route})
            else:
                mode = practice_mode(text)
                if mode:
                    return service.finish_turn(r["id"], practice=mode)
                if current_balance_question(text):
                    gap = feedback_text.Gap("unverified", "实时账户余额", via="账户页面")
                    return service.finish_turn(r["id"], text=gap, focus="核对余额的时效")
                if not metadata.get("media_ref") and media_type == "text":
                    visit = Visit(service, r, zone=timezone_name) if owner_chat and not in_call else None
                    if visit:
                        if follow := await chat_search.continue_lookup(service, r, text, router, timezone_name, visit):
                            (reply, route), refs = follow
                            return service.finish_turn(r["id"], text=reply, metadata=route, snapshot=refs,
                                                       method_trial=visit.trial, presentation=visit.presentation)
                    found = await chat_search.lookup(text, metadata.get("session_id"), r["id"], db, router, forecasts,
                                                     owner_text=owner_chat and not in_call, timezone_name=timezone_name, visit=visit)
                    if found is not None:
                        reply, route = found
                        return service.finish_turn(r["id"], text=reply, metadata=route,
                                                   method_trial=visit and visit.trial, presentation=visit and visit.presentation)
            cue = service.recall_query(text)
            requested = explicit_recall(text) or cue != text
            budget = EXPLICIT_RECALL_TIMEOUT if requested else CHAT_RECALL_TIMEOUT
            recalled = (await recall_memories(cue, lookup=True, timeout=budget))["results"]
            recalled = accessible_memories(recalled, r["created_at"], requested, text)
            context, context_snapshot = service.model_context(
                text, recalled=recalled, session_id=metadata.get("session_id"),
                attachment_source=attachment_route.get("attachment_source_turn_id"),
                include_calls=owner_chat and bool(in_call),
            )
            if dialogue and not attachment and not in_call and routing in ("local_only","auto"):
                context["grounded_facts"]=grounding.frame(db,timezone_name,context_snapshot)
            if live_audio:
                context["live_audio"] = True
            snapshot = {**context_snapshot, **snapshot}
            world = {item.get("assessment", "reported") for item in context["entries"] if item["kind"] == "world_claim"}
            if world:
                preview = None
                routing = "local_only"
            if dialogue and attachment is None and context.get("query_subject") != "owner":
                state = await asyncio.to_thread(read_pet_state, service, autonomy)
                context["assistant_expression"] = {
                    "kind": "assistant_expression", "mood": state["label"], **read_persona(),
                }
                expression = await asyncio.to_thread(home_chat.expression, db)
                if expression:
                    context["assistant_expression"]["home_life"] = expression
                tone = conversation_tone(text, r["id"], datetime.fromisoformat(r["created_at"]), context["entries"])
                if tone:
                    context["assistant_expression"]["conversation_tone"] = {
                        "tone": tone["tone"], "strength": tone["strength"],
                    }
            capabilities = chat_actions(True) if dialogue and attachment is None else {}
            if capabilities:
                context["ability_facts"] = capability_center.compact(capabilities)
                if look := await asyncio.to_thread(wardrobe.active, db):
                    context["current_appearance"] = look
                if not in_call or language_hint:
                    # A queued call may outlive a pause or a forget request.
                    profile = await asyncio.to_thread(language_dialogue.read, db)
                    spoken = bool(in_call or media_type == "audio")
                    entries = language_dialogue.active(profile, spoken=spoken)
                    current_hint = language_dialogue.terms.hint(text, entries, spoken=spoken)
                    language_hint = current_hint if not language_hint or current_hint == language_hint else None
                if language_hint:
                    routing = "local_only"
                    context.update(_language_context(text, language_hint, entries))
                    language_hint = context.get("language_hint")
                    if context.get("language_definition"):
                        # Wait for the consistency check before displaying any part of this answer.
                        preview = None
                if lessons := growth.verified_lessons(db):
                    context["verified_lessons"] = lessons
            if attachment is None:
                actions = dict(capabilities or chat_actions(owner_chat)) if chat_capabilities.describes_tools(text) else {}
                actions.pop("initiative", None)
                if dialogue and growth_chat.needs_receipt(text):
                    actions["schedule"] = "可以设置提醒和待办。本轮未获得建卡回执，请核对缺少的事项、日期或时间。"
                if dialogue and chat_capabilities.mentions_contact(text):
                    includes_contact = True
                    actions["initiative"] = "主动联系（当前设置）" + capabilities["initiative"]
                if actions:
                    context["chat_capabilities"] = list(actions.values())
            verified = any(entry.get("recall_mode") == "source_lookup" for entry in context["entries"])
            if requested or any(item["recall_mode"] == "source_lookup" for item in recalled):
                context["source_check"] = "verified" if verified else "no_matching_original"
            focus = service.select_focus(text, context, snapshot, requested or verified)
            decision = None
            if owner_chat:
                context["memory_relevance"] = {item["id"]: item["recall_rank"] for item in recalled}
                decision = await asyncio.to_thread(attend, service, r, text, context, snapshot,
                                                   conversational=conversational and attachment is None)
                focus = decision["workspace"]["focus"]
            if attachment is not None:
                context["attachment"] = attachment
                routing = "local_only"
            if call_followup and not context.get("query_subject"):
                entry, refs = call_followup
                context["entries"].append(entry)
                snapshot.update(refs)
            if dialogue and attachment is None and not in_call and not requested:
                if not verified and service.attach_initiative_reply(r, context, snapshot):
                    routing = "local_only"
                context["choose_reply_mode"] = True
                if media_type == "text" and not chat_voice.voice_answer_question(r["text"]):
                    context["choose_card"] = True
                    context["choose_plan"] = not verified and not metadata.get("media_ref")
            review = None
            if world.intersection(("disputed", "ambiguous", "hypothesis", "prediction")):
                review = "recheck"
                context["task_review"] = {"level": review, "evidence": sorted(world)}
            elif capabilities and not requested and not verified:
                review = awareness.prepare_review(service, r, text, context, snapshot, capabilities, decision,
                                                  live=bool(in_call))
                if review:
                    preview = None
                    # Neither a challenge nor research is a new execution instruction.
                    if review in ("recheck", "research"):
                        context["choose_plan"] = False
            if (capabilities and not language_hint and not requested and not verified
                    and not review and read_tools.eligible(text)):
                context["read_tools"] = read_tools.catalog(capabilities)
                if owner_chat and not metadata.get("call_only") and not metadata.get("media_ref"):
                    context["read_tools"].update(workbench.catalog(service))
                if read_tools.offers(text):
                    preview = None
            if language_hint or world:
                context["choose_plan"] = context["choose_card"] = False
            # Do not stream a tentative promise before checking a scheduling receipt.
            if dialogue and (growth_chat.needs_receipt(text) or action_check.needs_check(text)
                             or grounding.SENSITIVE_CLAIMS.search(text)):
                preview = None
            result = await router.answer(r, text, routing, context, snapshot, **({"preview": preview} if preview else {}))
            planned_locally = result.route.get("provider") == "ollama" and not result.route.get("cloud_used") and not result.error
            steps = getattr(result, "read_plan", None)
            if planned_locally and steps and context.get("read_tools") and not getattr(result, "action_plan", None):
                if owner_chat and not metadata.get("call_only") and not metadata.get("media_ref"):
                    if handled := await workbench.propose(service, r, text, steps):
                        return handled
                verified_reply = await read_tools.execute(text, steps, capabilities, forecasts)
                if verified_reply:
                    return service.finish_turn(r["id"], text=verified_reply, snapshot=snapshot, cognition=decision,
                                               metadata={"provider": "verified_tools", "cloud_used": False,
                                                         "tools": [step.tool for step in steps]})
            if review:
                result.route["review_level"] = review
            if planned_locally and context.get("choose_plan") and getattr(result, "action_plan", None) and not steps:
                planned = task_plan.offer(service, r, result.action_plan, timezone_name, snapshot, capabilities)
                if planned is not None:
                    return planned
        except growth_chat.InvalidCardReceipt as exc:
            # The first transaction, including every card and event, was rolled back.
            return service.finish_turn(
                r["id"], text="保存结果与请求不一致，这次未建卡。请核对后重试。",
                metadata={"provider": "reminders", "cloud_used": False},
                growth_issue="missing_receipt", failed_rule=exc.rule,
            )
        except asyncio.CancelledError:
            service.finish_turn(r["id"], error="request_cancelled", snapshot=snapshot)
            raise
        except Exception:
            # No provider text or credentials in errors. Dispatch reservations remain durable.
            return service.finish_turn(r["id"], error="model_failed", snapshot=snapshot)
        if language_hint:
            result.route["language_hint"] = True
        if tone and result.reply and result.route.get("provider") == "ollama" and not result.route.get("cloud_used"):
            result.route["conversation_tone"] = tone
        if includes_contact:
            result.route["contact_status"] = True
        reply = result.reply
        if dialogue and not attachment and not requested and not verified:
            if corrected := grounding.recheck(text, reply, timezone_name):
                return local("local_facts", corrected, snapshot=snapshot, focus="核实回答依据")
        if reply and world.intersection(("prediction", "hypothesis")):
            reply = f"{awareness.TENTATIVE}。{reply}"
        presentation = getattr(result, "presentation", None)
        if (not world and reply and dialogue and not attachment and context.get("choose_card")
                and re.search(r"卡片|对照|对比|比较", text)
                and result.route.get("provider") == "ollama" and result.route.get("local_outcome") == "answered"
                and not result.route.get("cloud_used") and not result.proposals
                and not result.action_plan and not result.read_plan and result.route.get("reply_mode") != "voice"
                and not dynamic_cards._model_layout(reply, presentation)):
            presentation = await router.group_for_display(text, reply) or presentation
        return service.finish_turn(
            r["id"],
            text=reply,
            error=result.error,
            snapshot=snapshot,
            metadata={**result.route, **attachment_route},
            capabilities=capabilities,
            proposals=[] if language_hint or world else result.proposals,
            presentation=None if world else presentation,
            cognition=decision,
            focus=focus,
        )

    duplex = DuplexRuntime(db, service, run_turn, voice)
    async def see(image, words, evidence):
        return await live_senses.observe(router, image, words, evidence)
    duplex.see = see
    duplex.forecasts = forecasts
    mobile_calls = MobileCalls(duplex)
    app.state.duplex = duplex

    data_root = os.getenv("FAIRY_DATA_ROOT")
    home_root = Path(data_root) if data_root else None
    modern = home_root is not None and storage_layout.is_v12(home_root)
    app.state.worker_state_dir = str(storage_layout.state_dir())
    state_dir = Path(app.state.worker_state_dir).absolute()
    app.state.backup_dir = os.getenv(
        "FAIRY_BACKUP_DIR", str((home_root if modern else state_dir.parent) / "backups")
    )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Validation errors must never echo write-only provider credentials.
        return JSONResponse(
            {
                "detail": [
                    {"loc": e["loc"], "type": e["type"], "msg": e["msg"]}
                    for e in exc.errors()
                ]
            },
            status_code=422,
        )

    local_hosts = {"127.0.0.1", "localhost", "::1", "testserver"}

    def lan_hosts():
        if os.getenv("FAIRY_ALLOW_LAN") != "1":
            return set()
        return {item.strip().casefold() for item in os.getenv("FAIRY_ALLOWED_HOSTS", "").split(",")
                if item.strip()}

    @app.middleware("http")
    async def local_boundary(request, call_next):
        host = request.url.hostname
        if (host or "").casefold() not in local_hosts | lan_hosts():
            return JSONResponse({"detail": "loopback_host_required"}, status_code=421)
        origin = request.headers.get("origin")
        if origin and not matching_origin(origin, host, request.url.port, request.url.scheme):
            return JSONResponse({"detail": "same_origin_required"}, status_code=403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    secret = token if token is not None else os.getenv("FAIRY_TOKEN", "")

    web_login = WebLogin(os.getenv("FAIRY_WEB_PASSWORD_FILE"))
    web_login.register(app)

    async def auth(request: Request, authorization: str = Header(default="")):
        if not secret:
            fail(503, "server_token_not_configured")
        if secrets.compare_digest(
            authorization.encode(), ("Bearer " + secret).encode()
        ):
            return {"principal": "owner", "device_id": None}
        if mobile := web_login.bearer_session(authorization):
            return {"principal": "owner", "device_id": None, "web_session": mobile}
        if authorization.startswith("Bearer fd_"):
            device_id = devices.authenticate(authorization[7:])
            if device_id:
                return {"principal": "device", "device_id": device_id}
        session_id = request.cookies.get(COOKIE)
        if not authorization and web_login.authenticated(session_id):
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                web_login.require_origin(request)
            return {"principal": "owner", "device_id": None, "web_session": session_id}
        fail(401, "unauthorized")

    async def key(idempotency_key: str = Header(min_length=1, max_length=128)):
        return idempotency_key

    def owner_only(session):
        if session["device_id"]:
            fail(403, "master_token_required")

    def file_owner(session=Depends(auth)):
        owner_only(session)

    def host_check(request: Request, session=Depends(auth)):
        if db.standby:
            # On a restored copy only the master can inspect the local projections.
            # No camera, peer, active session, refresh, call or tool request is admitted.
            path = request.url.path.removeprefix("/v2").removeprefix("/api/v1")
            if session.get("device_id") or session.get("web_session"):
                fail(403, "master_token_required")
            if request.method == "GET" and (path in ("/files/content", "/cognition/snapshot") or
                                            path.startswith(("/home/spaces/", "/home/gaps/"))):
                return
            if request.method == "POST" and path == "/home/sync":
                with db.sessions() as s:
                    row = embodiment.authority(s)
                    if row and row.status == "active" and view(row)["host"] == embodiment.host_id():
                        return
            fail(409, "host_read_only")
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            with db.sessions() as s:
                embodiment.require_active(s)

    api = FastAPI(dependencies=[Depends(auth), Depends(host_check)])
    from . import capability_review, language_profile, method_memory
    capability_review.register(api, service, file_owner, key, lambda: chat_actions(True, verify=True), state_dir)
    method_memory.register(api, db, file_owner)
    language_profile.register(api, db, file_owner)
    from . import health_plan, workbench
    workbench.register(api, service, file_owner)
    health_plan.register(api, db, file_owner)
    embodiment.register(api, file_owner, service)
    live_senses.register(api, file_owner, db, duplex, auth, web_login.authenticated)

    def current_body():
        return embodiment.project(service, duplex, file_root, mac_bridge)

    register_mobile_status(api, db, app.state.worker_state_dir, file_owner)
    from . import wardrobe
    wardrobe.register(api, db, file_owner, router, forecasts)
    growth_api.register(api, db, file_owner, app.state.worker_state_dir, lambda: chat_actions(True))
    api.add_exception_handler(RequestValidationError, validation_error)

    @app.get("/healthz")
    def health():
        return {"status": "ok", "version": "0.3.0", "runtime": "development"}

    @api.get("/capabilities")
    def capabilities():
        with db.sessions() as session:
            configured = [
                row for row in service.rows(session, "config") if row.status == "active"
            ]
            config = json.loads(configured[0].payload) if configured else {}
        return {
            "scope": "owner",
            "principal": "confirmed_by_token",
            "storage": db.engine.dialect.name,
            "data_directory": os.getenv("FAIRY_DATA_ROOT"),
            "web_search": bool(web_search.search_url()),
            "location_status": True,
            "mobile_inbox": True,
            "mobile_inbox_actions": True,
            "session_history": True,
            "character_art": {
                part: (root / f"fairy-{part}.png").is_file()
                for part in ("character", "blink", "speak")
            },
            "identity_portrait": bool(wardrobe.active(db)) or bool(os.getenv("FAIRY_DATA_ROOT") and (Path(os.environ["FAIRY_DATA_ROOT"]) / "identity/avatar/portrait.png").is_file()),
            "text_model": bool(model_settings.runtime()["ollama_model"]),
            "primary_provider": "ollama",
            "cloud_fallback_configured": model_settings.public()["cloud_ready"],
            "reviewed_memory": True,
            "device_pairing": True,
            "device_revocation": True,
            "memory_corrections": True,
            "text_materials": True,
            "document_formats": [
                ".txt",
                ".md",
                ".pdf",
                ".docx",
                ".png",
                ".jpg",
                ".jpeg",
                ".heic",
                ".tiff",
            ],
            "source_review": True,
            "source_version_refresh": True,
            "scheduled_source_refresh": True,
            "world_claims": True,
            "world_context": True,
            "fixed_choice_assessments": True,
            "model_quiz_drafts": True,
            "skills_registry": True,
            "mac_read_only": True,
            "mac_ax_tree_read_only": True,
            "autonomy_queue": True,
            "autonomy_goal_ledger": True,
            "evolution_lab": True,
            "evolution_lessons": True,
            "full_duplex_voice": True,
            "duplex_delegation": True,
            "duplex_barge_in": True,
            "worker_status_endpoint": True,
            "cross_page_event_sync": True,
            "local_notification_center": True,
            "local_tts": voice.status()["local_tts"],
            "local_asr": voice.status()["local_asr"],
            "semantic_model_embeddings": semantic.configuration()["enabled"],
            "mac_execute": bool(config.get("mac_execute")),
            "mac_execute_scope": (
                "allowlisted_app_launch" if config.get("mac_execute") else "disabled"
            ),
            "mac_file_write": bool(config.get("mac_file_write")),
            "mac_file_write_scope": (
                "allowlisted_directory_create_only"
                if config.get("mac_file_write")
                else "disabled"
            ),
            "video": bool(video_room()),
            "automatic_mastery": False,
            "vector_search": True,
            "vector_search_mode": (
                "ollama_semantic_rerank_with_local_character_fallback"
                if semantic.configuration()["enabled"]
                else "local_character_vector_hybrid"
            ),
            "semantic_model": semantic.configuration()["model"],
            "wardrobe_rendering": True,
        }

    @api.get("/models/config")
    def get_models():
        return model_settings.public()

    @api.put("/models/config")
    def set_models(body: ModelConfig):
        return model_settings.save(body)

    @api.get("/models/ollama")
    async def local_models():
        return await router.installed()

    @api.get("/semantic/status")
    def semantic_status():
        return semantic.configuration()

    @api.get("/models/invocations")
    def invocations(limit: int = Query(default=100, ge=1, le=1000)):
        return service.list("model_invocation")[-limit:]

    @api.get("/models/budget")
    def model_budget():
        return router.cloud_budget()

    from .sessions import conversation_routes, session_routes

    api.include_router(session_routes(service), dependencies=[Depends(file_owner)])

    @api.post("/turns")
    async def turn(body: TurnInput, request: Request, k=Depends(key), principal=Depends(auth)):
        if body.device_location or body.media_ref or body.retry_of or chat_voice.voice_reply_text(body.text) or chat_voice.voice_answer_question(body.text):
            owner_only(principal)
        return await run_turn(key=k, owner_chat=principal["principal"] == "owner",
                              timezone_name=request.headers.get("x-fairy-timezone"), device_location=body.device_location,
                              **body.model_dump(exclude={"device_location"}))

    @api.post("/turns/stream")
    async def streamed_turn(body: TurnInput, request: Request, k=Depends(key), principal=Depends(auth)):
        if body.device_location or body.media_ref or body.retry_of or chat_voice.voice_reply_text(body.text) or chat_voice.voice_answer_question(body.text):
            owner_only(principal)
        return streams.response(lambda preview: run_turn(
            key=k, preview=preview, owner_chat=principal["principal"] == "owner",
            timezone_name=request.headers.get("x-fairy-timezone"), device_location=body.device_location,
            **body.model_dump(exclude={"device_location"})
        ))

    @api.post("/turns/{id}/practice-feedback")
    def practice_feedback(id: str, body: PracticeFeedback, k=Depends(key)):
        return record_feedback(service, id, body.outcome, k)

    @api.get("/ping")
    def ping():
        return {"status": "ok"}

    @api.get("/turns", dependencies=[Depends(file_owner)])
    def turns(limit: int | None = Query(None, ge=1, le=100)):
        with db.sessions() as s:
            recent = s.scalars(select(Record).where(
                sql_text("""NOT EXISTS (SELECT FROM records topic WHERE topic.scope='owner'
                    AND topic.kind='chat_session' AND topic.status='deleted'
                    AND topic.id=coalesce(records.payload::jsonb->>'session_id','legacy'))"""),
                Record.scope == "owner", Record.kind == "turn",
                Record.status.not_in(("deleted", "invalidated", "call_summary")),
                sql_text("records.payload::jsonb->>'call_only' IS DISTINCT FROM 'true'"),
            ).order_by(Record.created_at.desc(), Record.id.desc()).limit(limit)).all()
            return [view(row) for row in reversed(recent)]

    @api.get("/turns/{id}/receipt", dependencies=[Depends(file_owner)], response_model=TurnReceipt)
    def turn_receipt(id: str, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return service.turn_receipt(id)

    @api.post("/turns/{id}/cancel", dependencies=[Depends(file_owner)])
    def cancel(id: str):
        return service.cancel(id)

    @api.get("/memories")
    async def memories(q: str = Query(default="", max_length=1000)):
        return await recall_memories(q, lookup=True) if q else service.list("memory")

    @api.post("/memories")
    def memory(body: Memory, k=Depends(key)):
        return service.memory(body.text, body.source_ids, k)

    @api.get("/memory/proposals")
    def memory_proposals():
        return service.list("memory_proposal")

    @api.post("/memory/proposals")
    def memory_proposal(body: MemoryProposal, k=Depends(key)):
        return service.propose(body.text, body.source_id, k)

    @api.post("/memory/proposals/{id}/review")
    def review_memory(id: str, body: MemoryReview, k=Depends(key)):
        return service.review(id, body.revision, body.decision, k, subject=body.subject)

    @api.patch("/memories/{id}")
    def correct_memory(id: str, body: MemoryCorrection, k=Depends(key)):
        return service.correct(
            id, body.revision, body.text, body.reason, k, subject=body.subject
        )

    @api.get("/memories/{id}/history")
    def memory_history(id: str):
        return service.history(id)

    @api.get("/sources/{id}", dependencies=[Depends(file_owner)])
    def original_source(id: str):
        with db.sessions() as s:
            r = service.get(s, id)
            if r.kind not in ("evidence", "material") or r.status != "active":
                fail(404, "source_not_available")
            return view(r)

    @api.delete("/memories/{id}")
    def forget_memory(id: str, revision: int = Query(ge=1)):
        with db.sessions() as s:
            service.get(s, id, "memory")
        return service.invalidate(id, revision)

    @api.delete("/records/{id}", dependencies=[Depends(file_owner)])
    def delete(id: str, revision: int = Query(ge=1)):
        return service.invalidate(id, revision)

    @api.post("/learning/links")
    async def import_link(body: LinkInput, k=Depends(key)):
        try:
            validate_url(body.url)
        except ValueError:
            fail(422, "public_https_url_required")
        return await asyncio.to_thread(
            KnowledgeService(db).link, body.url, body.title, k, fetch_text
        )

    @api.get("/learning/links")
    def links():
        return service.list("link_import")

    @api.get("/learning/sources")
    def sources():
        with db.sessions() as s:
            schedules = {
                json.loads(row.payload).get("source_id"): view(row)
                for row in service.rows(s, "source_refresh_schedule")
                if row.status == "active"
            }
            results = []
            for row in service.list("material"):
                source = service.get(s, row["id"], "material")
                row["source_eligible"] = service.source_eligible(source)
                row["refresh_schedule"] = schedules.get(row["id"])
                results.append(row)
            return results

    @api.patch("/learning/sources/{id}")
    def source_review(id: str, body: SourceReview):
        return KnowledgeService(db).source_review(
            id, body.revision, body.rating, body.reason, body.expires_at
        )

    @api.post("/learning/sources/{id}/refresh")
    async def source_refresh(id: str, body: SourceRefresh, k=Depends(key)):
        return await asyncio.to_thread(
            KnowledgeService(db).refresh_source,
            id,
            body.revision,
            k,
            fetch_text,
        )

    @api.post("/world/claims")
    def claim(body: WorldClaim, k=Depends(key)):
        return KnowledgeService(db).claim(**body.model_dump(), key=k)

    @api.get("/world/claims")
    def world():
        return KnowledgeService(db).world()

    @api.patch("/learning/practice/{id}")
    def grade(id: str, body: PracticeGrade):
        return KnowledgeService(db).grade(id, body.revision, body.score, body.feedback)

    @api.post("/learning/quizzes")
    def create_quiz(body: QuizInput, k=Depends(key)):
        return AssessmentService(db).quiz(body, k)

    @api.post("/learning/quizzes/drafts")
    async def create_quiz_draft(body: DraftInput, k=Depends(key)):
        return await AssessmentService(db).draft_quiz(body, k, router)

    @api.get("/learning/quizzes/drafts")
    def quiz_drafts():
        return service.list("quiz_draft")

    @api.post("/learning/quizzes/drafts/{id}/approve")
    def approve_quiz_draft(id: str, body: DraftApproval, k=Depends(key)):
        return AssessmentService(db).approve_draft(id, body, k)

    @api.post("/learning/quizzes/drafts/{id}/reject")
    def reject_quiz_draft(id: str, body: DraftReject):
        return AssessmentService(db).reject_draft(
            id, body.revision, body.reason
        )

    def assessment_records(kind):
        rows = service.list(kind)
        ids = sorted({ref for row in rows for ref in row.get("source_ids", [])})
        eligible = set()
        with db.sessions() as session:
            for start in range(0, len(ids), 1000):
                sources = session.scalars(select(Record).where(
                    Record.scope == "owner", Record.id.in_(ids[start:start + 1000])
                ))
                eligible.update(source.id for source in sources if service.source_eligible(source))
        for row in rows:
            refs = row.get("source_ids", [])
            row["source_eligible"] = bool(refs) and eligible.issuperset(refs)
        return rows

    @api.get("/learning/quizzes")
    def quizzes():
        return assessment_records("quiz")

    @api.post("/learning/quizzes/{id}/runs")
    async def run_quiz(id: str, body: RunInput, k=Depends(key)):
        return await AssessmentService(db).run(id, body.mode, k, router)

    @api.get("/learning/assessment-runs")
    def assessment_runs():
        return assessment_records("assessment_attempt")

    @api.post("/learning/assessment-runs/{id}/cancel")
    def stop_assessment(id: str):
        with db.tx() as s:
            r = service.get(s, id, "assessment_attempt")
            if r.status == "pending":
                r.status = "interrupted"
                r.revision += 1
                for invocation in service.rows(s, "model_invocation"):
                    data = json.loads(invocation.payload)
                    if data.get("turn_id") == id and invocation.status == "started":
                        invocation.status = "unknown"
                        invocation.revision += 1
                        data.update(
                            error="request_cancelled",
                            finished_at=now(),
                        )
                        invocation.payload = json.dumps(data)
            return view(r)

    @api.post("/learning/materials")
    def material(body: Material, k=Depends(key)):
        return service.material(body.title, body.text, k)

    @api.get("/transfers")
    def transfers(session=Depends(auth)):
        owner_only(session)
        return service.list("file_transfer")

    def transfer_root():
        directory = os.environ.get("FAIRY_DATA_ROOT") or app.state.worker_state_dir
        return Path(directory) / "transfers"

    @api.post("/transfers")
    def upload_transfer(body: FileMaterial, k=Depends(key), session=Depends(auth)):
        owner_only(session)
        name = body.filename.strip()
        if name in ("", ".", "..") or "/" in name or chr(92) in name or any(ord(ch) < 32 for ch in name):
            fail(422, "invalid_filename")
        try:
            content = base64.b64decode(body.content_base64, validate=True)
        except (ValueError, binascii.Error):
            fail(422, "invalid_file_encoding")
        if not 0 < len(content) <= 1048576:
            fail(422, "transfer_size_out_of_range")
        digest = hashlib.sha256(content).hexdigest()
        data = {"filename": name, "size": len(content), "sha256": digest}
        directory = transfer_root()
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with db.tx() as tx:
            fingerprint = {"kind": "file_transfer", **data}
            prior = service.replay(tx, k, fingerprint)
            if prior is not None:
                return prior
            try:
                _, stamp = file_plan.transfer(directory.absolute(), digest, publish=content)
            except (OSError, ValueError):
                fail(409, "transfer_content_unavailable")
            row = db.add(tx, "owner", "file_transfer", data)
            file_plan.produced(db, tx, (directory / digest).absolute(), origin="transfer",
                               task_id=row.id, digest=digest, expected=stamp)
            result = view(row)
            db.emit(tx, "owner", "transfer.created", {"id": row.id})
            service.remember_result(tx, k, fingerprint, result)
            return result

    @api.get("/transfers/{id}")
    def download_transfer(id: str, session=Depends(auth)):
        owner_only(session)
        with db.sessions() as tx:
            row = service.get(tx, id, "file_transfer")
            if row.status != "active":
                fail(404, "transfer_unavailable")
            data = json.loads(row.payload)
        try:
            content, _ = file_plan.transfer(transfer_root().absolute(), data["sha256"])
        except (OSError, ValueError):
            fail(409, "transfer_content_unavailable")
        return Response(content, media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store",
                                 "Content-Disposition": "attachment; filename*=UTF-8''" + quote(data["filename"])})

    @api.post("/learning/files")
    def file_material(body: FileMaterial, k=Depends(key)):
        return LearningService(db).ingest(body.filename, body.content_base64, k)

    @api.get("/learning/courses/{id}/chunks")
    def course_chunks(id: str):
        with db.sessions() as s:
            service.get(s, id, "course")
        return sorted(
            [r for r in service.list("learning_chunk") if r["course_id"] == id],
            key=lambda r: r["index"],
        )

    @api.post("/learning/courses/{id}/practice")
    def practice(id: str, body: Practice, k=Depends(key)):
        return LearningService(db).practice(
            id, body.revision, body.answer, body.evidence, k
        )

    @api.get("/learning/courses/{id}/practice")
    def practices(id: str):
        with db.sessions() as s:
            service.get(s, id, "course")
        return [r for r in service.list("practice") if r["course_id"] == id]

    def current_learning_hits(ranked, limit=20):
        # Awaiting embeddings can overlap a review, expiry or withdrawal.
        # Check each page of chunks and all its references in one fresh read.
        results = []
        with db.sessions() as session:
            for start in range(0, len(ranked), limit):
                page = ranked[start:start + limit]
                ids = {ref for hit in page for ref in (hit["id"], *hit["source_ids"])}
                records = session.scalars(select(Record).where(Record.scope == "owner", Record.id.in_(ids)))
                live = {row.id: row.revision for row in records if service.source_eligible(row)}
                for hit in page:
                    if live.get(hit["id"]) == hit["revision"] and all(ref in live for ref in hit["source_ids"]):
                        results.append(hit)
                        if len(results) == limit:
                            return results
        return results

    @api.get("/learning/search")
    async def search_learning(q: str = Query(min_length=1, max_length=1000)):
        from .cognition import relevance

        candidates = []
        with db.sessions() as s:
            for row in service.rows(s, "learning_chunk"):
                if row.status != "active":
                    continue
                item = view(row)
                if any(not service.source_eligible(service.get(s, ref)) for ref in item["source_ids"]):
                    continue
                item["lexical_relevance"] = relevance(q, item["text"])
                candidates.append(item)
        # Bound model work by relevance, never by insertion order. All other
        # lexical matches remain eligible even if the model omits them.
        candidates.sort(key=lambda item: (-item["lexical_relevance"], item["id"]))
        reranked = await semantic.rerank(
            q,
            [
                {"id": item["id"], "text": item["text"]}
                for item in candidates[:200]
            ],
        )
        semantic_by_id = {item["id"]: item["semantic_relevance"] for item in reranked or []}
        results = []
        for item in candidates:
            lexical = item["lexical_relevance"]
            score = semantic_by_id.get(item["id"], 0)
            if lexical <= 0 and score < 0.68:
                continue
            if item["id"] in semantic_by_id:
                item["semantic_relevance"] = score
            item["relevance"] = lexical if reranked is None else round(lexical * 0.55 + max(0, score - 0.35) * 0.45, 6)
            results.append(item)
        results.sort(key=lambda item: (-item["relevance"], item["id"]))
        return {
            "results": current_learning_hits(results),
            "retrieval_mode": ("local_character_vector_hybrid_chunks" if reranked is None else
                               "ollama_semantic_rerank_with_local_character_fallback"),
            "semantic_available": reranked is not None,
        }

    @api.get("/learning/courses/{id}/effect")
    def learning_effect(id: str):
        with db.sessions() as s:
            course = service.get(s, id, "course")
        course_sources = set(json.loads(course.payload).get("source_ids", []))
        with db.sessions() as s:
            course_source_eligible = all(
                service.source_eligible(service.get(s, source_id))
                for source_id in course_sources
            )
        all_rows = [r for r in service.list("practice") if r["course_id"] == id]
        graded = sorted(
            [r for r in all_rows if r["evaluation"] != "ungraded"],
            key=lambda r: r["reviewed_at"],
        )
        assessment_attempts = []
        invalidated_assessment_attempts = 0
        with db.sessions() as s:
            for attempt in service.list("assessment_attempt"):
                if attempt.get("status") != "completed" or not course_sources & set(
                    attempt.get("source_ids", [])
                ):
                    continue
                refs = [
                    service.get(s, source_id)
                    for source_id in attempt.get("source_ids", [])
                ]
                if all(service.source_eligible(ref) for ref in refs):
                    assessment_attempts.append(attempt)
                else:
                    invalidated_assessment_attempts += 1
        return {
            "attempts": len(all_rows),
            "reviewed_attempts": len(graded),
            "source_eligible": course_source_eligible,
            "latest_score": (
                graded[-1]["score"] if graded and course_source_eligible else None
            ),
            "historical_latest_score": graded[-1]["score"] if graded else None,
            "initial_score": (
                graded[0]["score"] if graded and course_source_eligible else None
            ),
            "score_change": (
                graded[-1]["score"] - graded[0]["score"]
                if graded and course_source_eligible
                else None
            ),
            "model_assessment_runs": len(assessment_attempts),
            "invalidated_model_assessment_runs": invalidated_assessment_attempts,
            "model_assessment_latest": (
                {
                    "correct_count": assessment_attempts[-1]["correct_count"],
                    "total": assessment_attempts[-1]["total"],
                    "mode": assessment_attempts[-1]["mode"],
                }
                if assessment_attempts
                else None
            ),
            "method": "owner_rubric",
            "generalization_verified": False,
        }

    @api.get("/learning/courses")
    def courses():
        with db.sessions() as s:
            results = []
            for row in service.list("course"):
                course = service.get(s, row["id"], "course")
                data = json.loads(course.payload)
                row["source_eligible"] = all(
                    service.source_eligible(service.get(s, source_id))
                    for source_id in data["source_ids"]
                )
                results.append(row)
            return results

    @api.post("/learning/courses/{id}/assess")
    def assess(id: str, body: Assessment):
        return service.assess(id, body.revision, body.passed, body.evidence)

    @api.post("/skills/acquired")
    def acquire(course_id: str, k=Depends(key)):
        return service.acquire(course_id, k)

    @api.get("/skills")
    def skills():
        return service.list("acquired_skill")

    @api.post("/dynamic-cards/{turn_id}/feedback", dependencies=[Depends(file_owner)])
    def dynamic_card_feedback(turn_id: str, body: DynamicCardFeedback, k=Depends(key)) -> CardStyleReceipt:
        return dynamic_cards.feedback(service, turn_id, body.action, body.revision, k)

    @api.post("/cards", dependencies=[Depends(file_owner)])
    def card(body: Card, k=Depends(key)):
        return service.custom_card(
            body.title, body.text, body.subtype, body.remind_at, k,
            body.template_id, body.template_revision, repeat_yearly=body.repeat_yearly, zone_name=body.timezone,
        )

    @api.get("/cards", dependencies=[Depends(file_owner)])
    def cards():
        return service.list("card")

    @api.post("/cards/todos/snooze", dependencies=[Depends(file_owner)])
    def snooze_todos(body: SnoozeTodoGroup, k=Depends(key)) -> list[dict]:
        return todo_groups.snooze(service, [item.model_dump() for item in body.items], body.minutes, k)

    @api.post("/cards/{id}/respond")
    def respond_card(id: str, body: CardResponse, principal=Depends(auth), k=Depends(key)):
        owner_only(principal)
        if (body.action == "snooze") != (body.minutes is not None):
            fail(422, "snooze_minutes_required_only_for_snooze")
        return service.respond_card(id, body.revision, body.action, body.minutes, k)

    @api.get("/card-templates")
    def templates():
        return service.list("card_template")

    @api.post("/card-templates", dependencies=[Depends(file_owner)])
    def create_template(body: CardTemplate, k=Depends(key)):
        return service.create("card_template", body.model_dump(), k)

    @api.put("/card-templates/{id}", dependencies=[Depends(file_owner)])
    def update_template(id: str, body: CardTemplateUpdate):
        return service.update_card_template(
            id, body.revision, body.model_dump(exclude={"revision"})
        )

    @api.delete("/card-templates/{id}", dependencies=[Depends(file_owner)])
    def delete_template(id: str, revision: int = Query(ge=1)):
        return service.update_card_template(id, revision, None)

    @api.post("/approvals", dependencies=[Depends(file_owner)])
    def propose(body: ApprovalRequest, k=Depends(key)):
        return service.propose_note(body.title, body.text, k, body.template_id, body.template_revision)

    @api.get("/approvals", dependencies=[Depends(file_owner)])
    def approvals():
        return service.list("approval")

    @api.post("/approvals/{id}/choices", dependencies=[Depends(file_owner)])
    def choose(id: str, body: Choice, k=Depends(key)):
        return service.choose_note(
            id, body.revision, body.action_digest, body.choice, k
        )

    @api.get("/notes", dependencies=[Depends(file_owner)])
    def notes():
        return service.list("note")

    @api.get("/config", dependencies=[Depends(file_owner)])
    def config():
        return service.list("config")

    @api.put("/config")
    def set_config(body: Config, principal=Depends(auth)):
        owner_only(principal)
        data = body.model_dump(exclude={"revision"})
        autonomy.validate_config(data)
        return service.configure(body.revision, data)

    @api.get("/jobs")
    def jobs():
        return service.list("job")

    @api.get("/pet/state")
    def pet_state():
        return read_pet_state(service, autonomy)

    @api.get("/worker/status")
    def worker_status():
        status = read_status(app.state.worker_state_dir)
        if not status:
            return {"status": "missing", "alive": False}
        if not status.get("alive"):
            return {**status, "status": "offline"}
        return status

    @api.get("/maintenance/backup/status")
    def backup_status():
        return backup_health_status(app.state.backup_dir)

    @api.post("/search/web")
    async def search_public_web(body: PublicSearch):
        return await web_search.search(body.query)

    @api.get("/identity/portrait")
    def identity_portrait():
        if result := wardrobe.portrait(db):
            return result
        root = os.getenv("FAIRY_DATA_ROOT")
        path = Path(root) / "identity/avatar/portrait.png" if root else None
        if not path or not path.is_file():
            fail(404, "portrait_unavailable")
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, no-store"})

    @api.get("/voice/status")
    def voice_status():
        return voice.status()

    @api.post("/voice/speak")
    def voice_speak(body: SpeechInput):
        from fastapi import Response
        from .speech_text import spoken_answer

        return Response(
            content=voice.speak(spoken_answer(body.text)),
            media_type="audio/wav",
            headers={"Cache-Control": "no-store"},
        )

    @api.post("/voice/transcribe")
    def voice_transcribe(body: TranscriptionInput):
        return voice.transcribe(body)

    @api.get("/mac/status", dependencies=[Depends(file_owner)])
    def mac_status():
        return mac_bridge.status()

    @api.get("/mac/apps", dependencies=[Depends(file_owner)])
    def mac_apps():
        return mac_bridge.applications()

    @api.get("/mac/files", dependencies=[Depends(file_owner)])
    def mac_files(path: str = Query(min_length=1, max_length=2000)):
        return mac_bridge.files(path)

    @api.get("/skills/registry", dependencies=[Depends(file_owner)])
    def skill_registry():
        return skill_service.registry()

    @api.post("/skills/registry/{id}/install", dependencies=[Depends(file_owner)])
    def install_skill(id: str):
        return skill_service.install(id)

    @api.post("/skills/registry/{id}/grant", dependencies=[Depends(file_owner)])
    def grant_skill(id: str, body: SkillGrantInput):
        return skill_service.grant(id, body)

    @api.post("/skills/registry/{id}/disable", dependencies=[Depends(file_owner)])
    def disable_skill(id: str):
        return skill_service.disable(id)

    @api.post("/skills/registry/{id}/invoke", dependencies=[Depends(file_owner)])
    async def invoke_skill(id: str, body: SkillInvokeInput):
        return await skill_service.invoke(id, body)

    @api.get("/autonomy/budget")
    def autonomy_budget():
        return autonomy.budget()

    @api.get("/autonomy/goals")
    def autonomy_goals():
        return autonomy.goals()

    @api.post("/autonomy/goals/{id}/start")
    def start_autonomy_goal(id: str, body: CandidateChoice):
        return autonomy.start(id, body.revision)

    @api.post("/autonomy/goals/{id}/pause")
    def pause_autonomy_goal(id: str, body: CandidateChoice):
        return autonomy.pause(id, body.revision)

    @api.post("/autonomy/goals/{id}/complete")
    def complete_autonomy_goal(id: str, body: GoalCompletion):
        return autonomy.complete(id, body.revision, body.summary)

    @api.post("/autonomy/goals/{id}/cancel")
    def cancel_autonomy_goal(id: str, body: CandidateChoice):
        return autonomy.cancel(id, body.revision)

    @api.get("/autonomy/candidates")
    def autonomy_candidates():
        return autonomy.list("autonomy_candidate")

    @api.post("/autonomy/refresh")
    def refresh_autonomy():
        autonomy.enforce_budget()
        return autonomy.refresh()

    @api.post("/autonomy/candidates/{id}/accept")
    def accept_candidate(id: str, body: CandidateChoice):
        return autonomy.accept(id, body.revision)

    @api.post("/autonomy/candidates/{id}/dismiss")
    def dismiss_candidate(id: str, body: CandidateChoice):
        return autonomy.dismiss(id, body.revision)

    @api.get("/evolution/experiments", dependencies=[Depends(file_owner)])
    def experiments():
        return evolution.list("evolution_experiment")

    @api.post("/evolution/experiments", dependencies=[Depends(file_owner)])
    def create_experiment(body: ExperimentInput, k=Depends(key)):
        return evolution.create(body, k)

    @api.post("/evolution/experiments/{id}/approve", dependencies=[Depends(file_owner)])
    def approve_experiment(id: str, body: EvolutionApproval):
        return evolution.approve(id, body.candidate)

    @api.post("/evolution/experiments/{id}/release", dependencies=[Depends(file_owner)])
    def release_experiment(id: str):
        return evolution.release(id)

    @api.get("/evolution/release", dependencies=[Depends(file_owner)])
    def current_release():
        return evolution.current_release()

    @api.post("/evolution/experiments/{id}/rollback", dependencies=[Depends(file_owner)])
    def rollback_experiment(id: str):
        return evolution.rollback(id)

    @api.get("/evolution/lessons", dependencies=[Depends(file_owner)])
    def evolution_lessons():
        return evolution.list("evolution_lesson")

    @api.get("/duplex/status")
    def duplex_status():
        return duplex.status()

    @api.get("/duplex/works")
    def duplex_works():
        return service.list("duplex_work")

    @api.post("/duplex/works/{id}/cancel")
    async def duplex_work_cancel(id: str):
        return await duplex.cancel_work(id)

    @api.get("/cognition/snapshot", response_model=CognitionSnapshot)
    def cognition(response: Response, session=Depends(auth)):
        response.headers["Cache-Control"] = "no-store"
        snapshot = cognition_snapshot(service)
        if session["principal"] == "owner" and not session["device_id"]:
            snapshot["awareness"] = awareness.project(service, snapshot, chat_actions(True))
            snapshot["embodiment"] = current_body()
            snapshot["file_overview"] = file_plan.overview(db)
        elif session["device_id"]:
            # A focus title, failure or checkpoint can reveal an owner's device state.
            snapshot["last_decision"] = None
        if session["device_id"] and snapshot["pending_turns"]:
            # The route is unknown until completion and pending inputs have
            # no device attribution. Never project their raw text or links.
            snapshot["pending_turns"] = []
            visible = {ref for group in ("memories", "courses", "goals")
                       for item in snapshot[group] for ref in item["evidence_ids"]}
            snapshot["sources"] = [item for item in snapshot["sources"] if item["id"] in visible]
            attention = snapshot["attention"]
            items = [item for item in (attention["focus"], *attention["alternatives"])
                     if item and item["kind"] != "pending_turn"]
            snapshot["attention"] = {"focus": items[0] if items else None, "alternatives": items[1:]}
        return snapshot

    default_files = storage_layout.area(home_root, "files") if home_root else state_dir / "files"
    file_root = Path(os.environ.get("FAIRY_FILES_ROOT") or default_files)
    from . import file_detail, file_plan, host_readings
    host_readings.register(service.read_tools, file_root)

    @contextmanager
    def audit_file_delete(path, is_dir, operation):
        # Keep owner file paths outside the general device-readable event stream.
        details = {"actor": "owner", "path": path, "is_dir": is_dir, "operation": operation}
        with db.tx() as tx:
            db.emit(tx, "file_audit", "file.delete_requested", details)
        with db.tx() as tx:
            if not is_dir:
                withdraw_file_evidence(tx, path)
                file_plan.removed(tx, path)
            db.emit(tx, "file_audit", "file.deleted", details)
            tx.flush()
            yield

    api.include_router(conversation_routes(service, file_owner))
    from .history_claims import history_claim_routes
    api.include_router(history_claim_routes(db, file_owner))
    from .initiative_routes import contact_routes
    api.include_router(contact_routes(db, file_owner))
    from .home_routes import home_routes
    from .home_courses import course_routes
    from .home_clips import clip_routes
    from .home_gaps import gap_routes
    from .home_topics import topic_routes
    from .home_tasks import home_task_routes
    from .home_learning import growth_routes
    from .home_wiki import wiki_routes
    from .home_match import match_routes
    from .home_media import media_routes
    from .home_wechat import wechat_routes
    from .home_study import study_routes
    from .home_compare import compare_routes
    from .home_life import life_routes
    from .home_continuity import continuity_routes, worker_summary

    api.include_router(wechat_routes(home, file_owner, web_login))
    api.include_router(match_routes(home, file_owner, key))
    api.include_router(media_routes(home, file_owner))
    api.include_router(home_routes(home, file_owner, key))
    api.include_router(course_routes(home, file_owner))
    api.include_router(clip_routes(home, file_owner))
    api.include_router(gap_routes(home, file_owner))
    api.include_router(topic_routes(home, file_owner))
    api.include_router(home_task_routes(home, file_owner, key))
    api.include_router(growth_routes(home, file_owner))
    api.include_router(wiki_routes(home, file_owner))
    api.include_router(study_routes(home, file_owner))
    api.include_router(compare_routes(home, file_owner))
    api.include_router(life_routes(home, file_owner))
    api.include_router(continuity_routes(home, file_owner, app.state.worker_state_dir))
    @api.get("/files/organization", dependencies=[Depends(file_owner)])
    def organization(response: Response, zone: str | None = None, view: str = "all", offset: int = Query(0, ge=0),
                     limit: int = Query(50, ge=1, le=200)):
        response.headers["Cache-Control"] = "private, no-store"
        if zone is not None and zone not in file_plan.ZONES:
            fail(422, "unknown_file_zone")
        return file_plan.catalog(service, zone=zone, view=view, offset=offset, limit=limit, state_dir=state_dir)

    file_detail.register(api, service, file_owner, state_dir)
    register_mobile_files(api, file_root, file_owner, audit_file_delete, db=db)
    resource_tools.register(app, api, db, file_owner, busy=lambda: bool(duplex.sessions))

    @api.get("/devices")
    def device_list():
        return devices.list()

    @api.post("/devices")
    def device_pair(
        body: DevicePair,
        k=Depends(key),
        session=Depends(auth),
    ):
        owner_only(session)
        return devices.pair(body.name, k)

    @api.post("/devices/{device_id}/revoke")
    def device_revoke(device_id: str, session=Depends(auth)):
        owner_only(session)
        return devices.revoke(device_id)

    def visible_events(query, session):
        query = query.where(Event.scope == "owner")
        if session["device_id"]:
            query = query.where(~Event.type.startswith("home."))
        return query

    @api.get("/events")
    def events(
        after: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=1000),
        session=Depends(auth),
    ):
        with db.sessions() as s:
            return [
                {
                    "seq": e.seq,
                    "type": e.type,
                    "payload": json.loads(e.payload),
                    "created_at": e.created_at,
                }
                for e in s.scalars(
                    visible_events(select(Event), session)
                    .where(Event.seq > after)
                    .order_by(Event.seq)
                    .limit(limit)
                )
            ]

    @api.get("/events/head")
    def events_head(session=Depends(auth)):
        with db.sessions() as s:
            value = s.scalar(
                visible_events(select(Event.seq), session)
                .order_by(Event.seq.desc())
                .limit(1)
            )
        return {"seq": value or 0}

    @api.get("/stream")
    async def stream(
        after: int = Query(default=0, ge=0),
        last_event_id: str | None = Header(default=None),
        session=Depends(auth),
    ):
        if last_event_id:
            try:
                after = max(after, int(last_event_id))
            except ValueError:
                fail(422, "invalid_event_cursor")

        async def generate():
            cursor = after
            while True:
                if session["device_id"] and not devices.active(session["device_id"]):
                    yield 'event: device.revoked\ndata: {"type":"device.revoked"}\n\n'
                    return
                if session.get("web_session") and not web_login.authenticated(session["web_session"]):
                    yield 'event: session.expired\ndata: {"type":"session.expired"}\n\n'
                    return
                batch = events(cursor, 100, session)
                for event in batch:
                    cursor = event["seq"]
                    yield f'id: {cursor}\nevent: {event["type"]}\ndata: {json.dumps(event)}\n\n'
                if not batch:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(generate(), media_type="text/event-stream")

    @api.post("/mac/runs")
    def mac():
        fail(501, "mac_execution_not_implemented_no_actions_performed")

    @api.post("/calls")
    def calls():
        fail(501, "media_transport_not_implemented")

    api.include_router(mobile_calls.routes(auth, owner_only))

    @api.post("/duplex/frame")
    async def call_frame(body: CallFrame, request: Request, k=Depends(key), principal=Depends(auth)):
        owner_only(principal)
        if not valid_camera_jpeg(body.jpeg):
            fail(422, "camera_frame_unavailable")
        return await run_turn(body.text, k, "local_only", session_id=body.session_id, owner_chat=True,
                              timezone_name=request.headers.get("x-fairy-timezone"), camera_image=body.jpeg)

    @app.websocket("/ws/v1/chat")
    @app.websocket("/v2/duplex/ws")
    async def duplex_ws(websocket: WebSocket):
        await websocket.accept()
        host = (websocket.url.hostname or "").casefold()
        client_host = (websocket.client.host if websocket.client else "").casefold()
        if host not in lan_hosts() and (host not in local_hosts or client_host not in local_hosts | {"testclient"}):
            await websocket.close(code=4421)
            return
        origin = websocket.headers.get("origin")
        same_origin = matching_origin(
            origin, websocket.url.hostname, websocket.url.port,
            "https" if websocket.url.scheme == "wss" else "http",
        )
        if origin and not same_origin:
            await websocket.close(code=4403)
            return
        try:
            first = await asyncio.wait_for(websocket.receive(), timeout=5)
        except (asyncio.TimeoutError, WebSocketDisconnect):
            await websocket.close(code=4401)
            return
        if first.get("type") == "websocket.disconnect":
            return
        try:
            hello = json.loads(first.get("text") or "")
        except ValueError:
            hello = {}
        if not isinstance(hello, dict) or hello.get("type") != "auth":
            await websocket.close(code=4401)
            return
        supplied = hello.get("token", "")
        device_id = None
        web_session = None
        if not secret or not isinstance(supplied, str):
            await websocket.close(code=4401)
            return
        if not secrets.compare_digest(supplied.encode(), secret.encode()):
            if supplied.startswith("fs_"):
                web_session = web_login.bearer_session("Bearer " + supplied)
            if supplied.startswith("fd_"):
                device_id = devices.authenticate(supplied)
            if not supplied and same_origin and web_login.authenticated(websocket.cookies.get(COOKIE)):
                web_session = websocket.cookies.get(COOKIE)
            if not device_id and not web_session:
                await websocket.close(code=4401)
                return
        turn_options = {}
        if "topic_id" in hello or "routing" in hello:
            topic = hello.get("topic_id")
            if not isinstance(topic, str) or not 1 <= len(topic) <= 64 or hello.get("routing") != "local_only":
                await websocket.close(code=4400)
                return
            try:
                with db.sessions() as s:
                    service.active_topic(s, topic)
            except HTTPException:
                await websocket.close(code=4404)
                return
            turn_options = {"session_id": topic, "routing": "local_only"}
        turn_options["owner_chat"] = device_id is None
        if hello.get("mobile_call") is True and device_id is None and turn_options.get("routing") == "local_only":
            turn_options["call_only"] = True
        if isinstance(hello.get("timezone"), str):
            turn_options["timezone_name"] = hello["timezone"]
        with db.sessions() as s:
            if not embodiment.matches(embodiment.authority(s)):
                await websocket.close(code=4403)
                return
        session = DuplexSession(websocket, duplex, "dx-" + secrets.token_hex(8), turn_options,
                                client_speech=hello.get("client_speech") is True,
                                segmented_audio=hello.get("segmented_audio") is True)
        duplex.sessions.add(session)
        await session.send({
            "type": "ready",
            "session_id": session.session_id,
            "topic_id": turn_options.get("session_id"),
            "routing": turn_options.get("routing", "auto"),
            "mobile_call": session.call_only,
            "state": "idle",
            "voice": voice.status(),
            "capabilities": {"barge_in": True, "backchannel_ignore": True, "delegation": True,
                             "live_vision": device_id is None and turn_options.get("routing") == "local_only",
                             "natural_vision": device_id is None and turn_options.get("routing") == "local_only",
                             "camera_frames": device_id is None and turn_options.get("routing") == "local_only"},
        })
        duplex.adopt_completed(session)

        async def watch_auth():
            while devices.active(device_id) if device_id else web_login.authenticated(web_session):
                await asyncio.sleep(1)
            session.close()
            try:
                await websocket.close(code=4401)
            except (RuntimeError, WebSocketDisconnect):
                pass

        watcher = asyncio.create_task(watch_auth()) if device_id or web_session else None
        try:
            while not session.closed:
                raw = await websocket.receive()
                if session.closed:
                    break
                if raw.get("type") == "websocket.disconnect":
                    break
                if raw.get("bytes"):
                    await session.handle_audio(raw["bytes"])
                elif raw.get("text"):
                    try:
                        msg = json.loads(raw["text"])
                    except ValueError:
                        await session.send({"type": "error", "detail": "invalid_json"})
                        continue
                    if isinstance(msg, dict):
                        await session.handle_json(msg)
                    else:
                        await session.send({"type": "error", "detail": "invalid_json"})
        except WebSocketDisconnect:
            pass
        finally:
            session.close()
            if watcher:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)

    app.mount("/v2", api)
    app.mount("/api/v1", api, name="mobile_v1")
    root = Path(
        os.getenv(
            "FAIRY_WEB_ROOT", str(Path(__file__).resolve().parents[2] / "apps/web")
        )
    )
    if root.exists():
        app.mount("/assets", StaticFiles(directory=root), name="assets")

        @app.get("/")
        def web_index():
            return FileResponse(root / "index.html")

        @app.get("/service-worker.js")
        def service_worker():
            return FileResponse(
                root / "service-worker.js",
                media_type="application/javascript",
                headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
            )

    return app
