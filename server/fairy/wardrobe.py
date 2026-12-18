"""Only shipped layers can be selected. Keep identity, appearance and private feedback separate."""
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from . import growth, initiative, world
from .home_routes import private
from .service import fail
from .store import Record

CAT = json.loads(Path(__file__).with_suffix(".json").read_text())
ROOT = Path(__file__).with_name("looks")
SLOTS = ("hair", "outfit", "makeup", "accessory")
SCOPE = "appearance_private"


def render(**look):
    for name, item in CAT.items():
        if look != item["look"] or not name.isascii() or not name.isalnum():
            continue
        path = ROOT / (name + ".png")
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
            break
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() == item["sha256"] and data.startswith(b"\x89PNG"):
            return data
    raise ValueError("unverified appearance")


def _read(s):
    row = s.scalar(select(Record).filter_by(scope=SCOPE, kind="wardrobe"))
    return row, json.loads(row.payload) if row else dict(mode="original", history=[], votes={})


def _key(look):
    return json.dumps([look[k] for k in SLOTS], ensure_ascii=False)


def _allowed(state):
    return {k:v["look"] for k,v in CAT.items() if v["sha256"] not in state.get("excluded", [])}


def _view(s, row, state):
    look = state.get("look")
    return dict(mode=state["mode"], revision=row.revision if row else 0, look=look,
                history=state["history"], liked=bool(look and state["votes"].get(_key(look)) == 1),
                learning=growth.settings(s)[0] != "off", reason=state.get("reason", ""),
                catalog=_allowed(state))


def _observe(s):
    at = world.clock().astimezone(initiative.ZONE)
    start = at.replace(hour=0, minute=0, second=0, microsecond=0)
    window = world.qualifiers("wardrobe", start.isoformat(), (start+timedelta(days=1)).isoformat(), "observation")
    active = s.scalar(select(Record.id).filter_by(scope="owner", kind="home_task", status="running").limit(1))
    night = at.hour < 6 or at.hour >= 20
    return dict(day=at.date().isoformat(), night=night, working=bool(active)), window


def _candidates(state, context, learning):
    previous = state.get("look")
    recent = [r["look"] for r in state["history"][-6:]]
    votes = state["votes"] if learning else {}
    def score(look):
        key = _key(look)
        match = int(context["night"] and look["expression"] == "轻松")
        match += int(context["working"] and look["expression"] == "专注")
        overlap = sum(sum(l[k] == look[k] for k in SLOTS) for l in recent)
        weight = sum(v * sum(a == look[k] for a, k in zip(json.loads(name), SLOTS)) for name, v in votes.items())
        seed = hashlib.sha256((context["day"] + key).encode()).hexdigest()
        return 4 * votes.get(key, 0) + max(-4, min(weight, 4)) + 2 * match - overlap, seed
    options = _allowed(state).values()
    return sorted((l for l in options if not previous or _key(l) != _key(previous)), key=score, reverse=True)


def _plan(s, state, force=False, manual=None):
    context, window = _observe(s)
    old = state.get("look")
    last = state.get("context", {})
    if not force and last == context:
        return False
    learned = growth.settings(s)[0] != "off" and bool(state["votes"])
    change = force or not old or context["day"] != last.get("day")
    if manual:
        candidates = [manual]
    elif change:
        candidates = _candidates(state, context, learned)[:3]
        if not candidates and not force and old in _allowed(state).values():
            candidates = [old]
    else:
        candidates = [old]
    for attempt, option in enumerate(candidates, 1):
        look = option
        try:
            digest = hashlib.sha256(render(**look)).hexdigest()
        except (KeyError, ValueError, OSError, RuntimeError, TypeError):
            continue
        reason = "手动搭配" if manual else ("任务进行中" if context["working"] else "夜间" if context["night"] else "日间")
        if not change:
            reason += " · 保留今天的穿搭"
        elif learned and not manual:
            reason += " · 参考了穿搭反馈"
        receipt = dict(look=look, at=world.clock().isoformat(), reason=reason,
                       window=window, attempts=attempt, digest=digest)
        state.update(look=look, context=context, reason=reason, history=[*state["history"][-13:], receipt])
        return True
    fail(503, "appearance_unavailable")


def _save(db, s, row, state):
    if row is None:
        row = db.add(s, SCOPE, "wardrobe", state)
    else:
        row.payload = json.dumps(state, ensure_ascii=False)
        row.revision += 1
    return _view(s, row, state)


def cycle(db):
    if db.standby:
        return False
    with db.sessions() as s:
        _, state = _read(s)
        if state["mode"] != "auto" or state.get("context") == _observe(s)[0]:
            return False
    with db.tx() as s:
        row, state = _read(s)
        if state["mode"] != "auto" or not _plan(s, state):
            return False
        _save(db, s, row, state)
        return True


def active(db):
    with db.sessions() as s:
        state = _read(s)[1]
        look = state.get("look")
        return look if look in _allowed(state).values() else None


def portrait(db):
    look = active(db)
    if look:
        try:
            return Response(render(**look), media_type="image/png", headers={"Cache-Control":"private, no-store"})
        except (KeyError, ValueError, TypeError, RuntimeError, OSError):
            return None


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0, strict=True)
    action: Literal["auto", "hold", "next", "like", "dislike", "forget", "reset", "wear", "exclude"]
    layers: dict[str, str] | None = None


class VoiceTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=240)


def register(api, db, owner, router):
    routes = APIRouter(prefix="/identity", dependencies=[Depends(owner), Depends(private)])

    @routes.get("/style")
    def style():
        with db.sessions() as s:
            return _view(s, *_read(s))

    @routes.get("/style/preview/{name}")
    def preview(name: str):
        with db.sessions() as s:
            if name not in _allowed(_read(s)[1]):
                fail(404, "unknown_layer")
        try:
            return Response(render(**CAT[name]["look"]), media_type="image/png", headers={"Cache-Control":"private, no-store"})
        except (ValueError, OSError):
            fail(503, "appearance_unavailable")

    @routes.post("/style")
    def edit(body: Edit):
        action = body.action
        with db.tx() as s:
            row, state = _read(s)
            if body.revision != (row.revision if row else 0):
                fail(409, "appearance_changed")
            if (action == "wear") != (body.layers is not None):
                fail(422, "invalid_layers")
            if action == "reset":
                state = dict(mode="original", history=[], votes={})
            elif action == "forget":
                state["votes"] = {}
            elif action in ("auto", "wear"):
                if action == "wear" and body.layers not in _allowed(state).values():
                    fail(422, "unknown_layer")
                state["mode"] = "auto" if action == "auto" else "hold"
                _plan(s, state, force=action == "wear" or not state.get("look"), manual=body.layers)
            elif not state.get("look"):
                fail(409, "appearance_inactive")
            elif action == "exclude":
                # A rejected likeness is a hard limit, independent of preference learning.
                state["votes"].pop(_key(state["look"]), None)
                state["excluded"] = sorted(set(state.get("excluded", [])) | {
                    item["sha256"] for item in CAT.values() if item["look"] == state["look"]})
                if _allowed(state):
                    _plan(s, state, force=True)
                else:
                    state.pop("look", None)
                    state.update(mode="original", reason="已排除全部候选，使用原肖像")
            elif action == "hold":
                state["mode"] = "hold"
            else:
                if action in ("like", "dislike"):
                    if growth.settings(s)[0] == "off":
                        fail(409, "growth_disabled")
                    state["votes"][_key(state["look"])] = 1 if action == "like" else -1
                if action != "like":
                    _plan(s, state, force=True)
            return _save(db, s, row, state)

    @routes.post("/voice-turn")
    async def voice(body: VoiceTurn):
        # Ephemeral inference. No chat session, retrieval, tool routing or cloud fallback.
        from urllib.parse import urlsplit
        from .models import ModelError
        conf = router.settings.runtime()
        base = conf["ollama_base_url"]
        if not conf["ollama_model"] or urlsplit(base).hostname not in {"localhost","127.0.0.1","::1"}:
            fail(503, "local_voice_unavailable")
        try:
            result = await router._json(base + "/api/chat", 12, body={
                "model":conf["ollama_model"], "stream":False, "think":False, "options":{"num_predict":96},
                "messages":[{"role":"system","content":"你是 Fairy，处于免解锁公开问答模式。只回答一般知识，简短口语。没有个人资料、实时数据或工具。涉及个人信息、实时查询或实际操作，请用户解锁后继续，禁止声称已执行。"},
                            {"role":"user","content":body.text}]})
            reply = result["message"]["content"].strip()
            if reply and not result["message"].get("tool_calls"):
                return {"reply":reply[:240]}
        except (ModelError, KeyError, TypeError, AttributeError):
            pass
        fail(503, "local_voice_unavailable")

    api.include_router(routes)
