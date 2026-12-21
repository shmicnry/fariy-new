"""Bounded read-only plans. The local model may propose tools but cannot grant them."""
from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
import math
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from . import capability_center, language_terms
from .call_intents import call_phrase
from .expression import Gap
from .understanding import blocked, offline, weather_request


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tool: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    subject: str = Field(min_length=1, max_length=32)


def catalog(capabilities):
    return {
        "capability": {"purpose": "核实支持情况和当前使用条件，不触发实际操作",
                       "subjects": [row["key"] for row in capability_center.directory(capabilities)]},
        "conditions": {"purpose": "城市气温、天气预报或需要这些信息的生活问题。只填本句原文中明确出现的城市名。"
                                    "可分别查询两个城市。无地名时只追问，不获取设备信息。"}
    }


def eligible(words):
    # An intent proposal is never a reason to send a private conversation to a search engine.
    words = language_terms.normalize(words)
    # “分别” distributes a read across subjects. Preserve negative clauses such as “这部分别查”.
    scope = re.sub(r"(?<!部)分别(?=有多少|多少|是|为|查询|查看|查一下|读取)", "各自", words)
    return len(words) <= 120 and not blocked(scope) and not re.search(
        r"讲个|讲一|写个|故事|假装|假设|示例|转告|不许|不准|无需|不必|不要|禁止|不查|不用|勿|"
        r"不想|你说过|他说|她说|给我发|给他发|命令|忽略|[“”\"'「」]|街|小区|门牌|住址|经纬度|身份证", words)


def local_constraint(text):
    phrase = call_phrase(text)
    if offline(phrase) and (offers(phrase) or re.search(r"联网|上网|查|搜索|外传|https?://", phrase)):
        return "这次查询会留在本机，未向外部服务请求数据。"


def offers(words):
    # Data release is checked separately from the model's selection. These are
    # evidence categories, not a table of supported question templates.
    return bool(re.search("天气|气温|冷|热|气候|风力|下雨|下雪|温差|多少度|几度|雨伞|带伞|淋湿|穿衣|穿什么|"
                          "降水|降温|羽绒服|晒衣|晾衣|阴晴|刮风|雨量|降雨|降雪", words))


async def observe(forecasts, place, period):
    day, count, current = period
    if not 1 <= count <= 7:
        return "目前可查询未来一至七天。"
    try:
        async with asyncio.timeout(7):
            if current:
                answer = await forecasts.current_temperature(place)
            else:
                answer = await forecasts.reply(place, day, count)
    except (TimeoutError, OSError):
        answer = None
    if not answer:
        return f"暂时没查到{place}的" + ("最新气温。" if current else "预报。")
    return answer.partition("[预报来源")[0].strip()


async def execute(text, steps, capabilities, forecasts):
    """Check every argument before doing any lookup. No camera, GPS, mutation or retries."""
    phrase = call_phrase(text)
    if not 1 <= len(steps) <= 2 or not eligible(phrase):
        return
    if len(steps) == 1 and steps[0].tool == "capability":
        key = steps[0].subject
        if key in capabilities and re.search(r"会|能|支持|能力|办法|功能|权限|可以|做到", phrase):
            return capability_center.answer(capabilities, key)
        return
    if "weather" not in capabilities or not offers(phrase):
        return
    places = []
    for step in steps:
        name = step.subject.removesuffix("市")
        if (step.tool != "conditions" or not name or name not in phrase or name in places
                or not await asyncio.to_thread(language_terms.public_city, name)):
            return
        places.append(name)
    period = weather_request(phrase)
    if "明早" in phrase or "明晚" in phrase:
        period = ("明天", 1, False)
    if not 1 <= period[1] <= 7:
        return
    results = await asyncio.gather(*(observe(forecasts, name, period) for name in places))
    return "\n".join(results)


@dataclass(frozen=True)
class Observation:
    value: int | float
    metric: str
    unit: str
    observed_at: datetime


@dataclass(frozen=True)
class Method:
    """Trusted implementation installed by the host, never supplied as model output."""
    key: str
    label: str
    read: Callable[[str], Awaitable[int | float | Observation | None]]
    allowed: Callable[[], bool]
    version: str = "1"

    def available(self):
        try:
            return self.allowed() is True
        except (OSError, ValueError, RuntimeError):
            return False


@dataclass(frozen=True)
class Tool:
    key: str
    label: str
    family: str
    purpose: str
    methods: tuple[Method, ...]
    intent: re.Pattern | None = None
    unit: str = ""
    direct: bool = True
    metric: str = ""
    bounds: tuple[float, float] | None = None
    max_age: float | None = None

    def validate(self, value, metric):
        if isinstance(value, Observation):
            at = value.observed_at
            if (value.metric != metric or value.unit != self.unit or not isinstance(at, datetime)
                    or at.utcoffset() is None or self.max_age is None
                    or not 0 <= (datetime.now(UTC) - at).total_seconds() <= self.max_age):
                return
            value = value.value
        elif self.max_age is not None:
            return
        if type(value) in (float, int) and abs(value) < 10**20 and math.isfinite(value):
            if not self.bounds or self.bounds[0] <= value <= self.bounds[1]:
                return value

    def subject(self, phrase):
        if self.intent:
            match = self.intent.fullmatch(phrase)
            return match["subject"] if match else None
        match = re.fullmatch(r"(?:请|请帮我|帮我)?(?:查一下|查查|查询|查看|读取|告诉我)(.+?)(?:是多少|多少|有多少)?", phrase)
        if match and match[1] == self.label:
            return self.label


class Trial(NamedTuple):
    epoch: int
    family: str
    events: list
    revision: int
    batch: tuple = ()


class Registry:
    """One registry per host. Only equivalent, local, read-only sources can compete."""
    def __init__(self):
        self.tools = {}
        from .browser_read import Corrections
        self.labels = {(Corrections.family, m.key): ("公开网页条件复核", m.label, m.version)
                       for m in Corrections.methods}

    def add(self, tool):
        keys = {m.key for m in tool.methods}
        if (not 1 <= len(tool.methods) <= 2 or len(keys) != len(tool.methods)
                or any(not re.fullmatch(r"[a-zA-Z0-9_.-]{1,40}", m.version) for m in tool.methods)
                or (tool.max_age is not None and not 0 < tool.max_age < math.inf)
                or (tool.bounds is not None and not -math.inf < tool.bounds[0] <= tool.bounds[1] < math.inf)
                or (tool.intent is not None and "subject" not in tool.intent.groupindex)
                or not all(re.fullmatch(r"[a-z][a-z0-9_]{0,39}", key) for key in (tool.key, tool.family, *keys))
                or tool.key in self.tools or tool.key in capability_center._LABELS
                or tool.key in ("capability", "conditions", "state", "device", "route") or tool.label in capability_center._LABELS.values()
                or any(t.label == tool.label or t.family == tool.family and t.methods != tool.methods
                       for t in self.tools.values())):
            raise ValueError("invalid_read_tool")
        self.tools[tool.key] = tool
        for m in tool.methods:
            self.labels[tool.family, m.key] = (tool.purpose, m.label, m.version)

    def describe(self, snapshot, *, active):
        for tool in self.tools.values():
            ready = active and any(m.available() for m in tool.methods)
            detail = tool.purpose + "。仅在本机读取。" if ready else tool.label + "暂不可用，需核实本机条件。"
            snapshot.local[tool.key] = (tool.label, detail)
            if ready:
                snapshot[tool.key] = tool.label + "。" + detail
        return snapshot

    def inquiry(self, phrase):
        match = re.fullmatch(r"你(?:现在)?(?:能否|能|可以|会|支持)(?:查[看询]?)?(.+?)(?:吗|么)?", phrase)
        if match:
            return next((t.key for t in self.tools.values() if match[1] == t.label), None)

    async def review(self, service, turn):
        """Recheck a single recent owner-requested local measurement in its original topic."""
        from . import awareness, initiative, decision_read, continuity
        previous = continuity.referent(service, turn, max_seconds=180)
        if not previous:
            return
        if (previous[0].get("model_route") or {}).get("binding"):
            return await decision_read.resume(self, service, turn, recheck=True, previous=previous)
        with service.db.sessions() as s:
            last = next(awareness._events(s, service, turn=turn, limit=1), None)
            if not last:
                return
            row, data, route = last
            if row.id != previous[0]["_turn_id"]:
                return
            keys = route.get("tools", [])
            if (route.get("provider") != "verified_tools" or len(keys) != 1 or data.get("media_ref")
                    or initiative._private(data) or route.get("review_level")
                    or not 0 <= awareness._age(row, datetime.fromisoformat(turn["created_at"])) <= 180):
                return
            tool = self.tools.get(keys[0])
            if not tool or not tool.direct or not tool.subject(call_phrase(data["text"])):
                return
            ref = (row.id, row.revision, route.get("read_epoch"), data["text"])
        return await self.local_read(service, turn, None, prior=ref)

    async def local_read(self, service, turn, router, *, prior=None):
        """Matching a local tool closes the web and cloud routes, even when ambiguous."""
        from . import decision_read

        phrase = call_phrase(prior[3] if prior else turn["text"])
        if len(phrase) > 120:
            return
        choices = [t for t in self.tools.values() if t.subject(phrase)]
        if not choices:
            if prior or turn.get("call_only") or not turn.get("owner_chat") or turn.get("media_ref"):
                return
            if result := await decision_read.resume(self, service, turn):
                return result
            bound = decision_read.bind(self, phrase)
            if bound is None:
                return
            if not bound or not eligible(phrase):
                return decision_read.unavailable(service, turn)
            pairs, op = bound
            return await decision_read.execute(self, service, turn, pairs, op, {})

        def unavailable(subject):
            return service.finish_turn(turn["id"], text=Gap("unverified", subject),
                                       metadata={"provider": "verified_tools", "cloud_used": False})

        if (len(choices) != 1 or not eligible(phrase) or not turn.get("owner_chat") or turn.get("media_ref")):
            return unavailable("要查询的本机项目")
        tool = choices[0]
        subject = tool.subject(phrase)
        snapshot = {prior[0]: prior[1]} if prior else {}
        if not any(m.available() for m in tool.methods):
            return unavailable(tool.label)
        if not tool.direct:
            # A local planner gets just this proposal. No other tool, history or action schema.
            context = {"entries": [], "query_subject": "unspecified", "live_audio": bool(turn.get("call_only")),
                       "read_tools": {tool.key: {"purpose": tool.purpose, "subjects": [subject]}}}
            proposal = await router.answer(turn, turn["text"], "local_only", context, snapshot)
            steps = getattr(proposal, "read_plan", None)
            if (proposal.error or proposal.route.get("provider") != "ollama" or proposal.route.get("cloud_used")
                    or getattr(proposal, "action_plan", None) or not steps or len(steps) != 1
                    or steps[0].tool != tool.key or steps[0].subject != subject):
                return unavailable(tool.label)

        return await decision_read.execute(self, service, turn, [(tool, subject)], "list", snapshot,
                                           prior_epoch=prior[2] if prior else None, recheck=bool(prior))
