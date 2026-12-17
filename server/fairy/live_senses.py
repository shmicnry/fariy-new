"""Volatile, demand-driven visual attention. No frame queue or transcript index."""
import asyncio
import base64
from collections import deque
from decimal import Decimal
from difflib import SequenceMatcher
import hashlib
import os
import re
from time import monotonic
import unicodedata
from uuid import uuid4

from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from . import bookstore, desktop_control, embodiment, mac_bridge_camera
from .service import fail
from .store import Record


_LABEL_QUESTION = re.compile(
    r"净含量|淨含量|容量|[几幾]公?升|多少(?:公?升|[毫豪][升生声]|ml|l)"
    r"|(?:瓶|罐|桶|杯|盒|饮料|水).{0,10}(?:多大|多少[毫豪]|能装多少)"
    r"|(?:多大|多少[毫豪]).{0,4}(?:瓶|罐|桶)|[毫豪]升", re.I
)
_DESCRIPTION = re.compile(r"牌子|什么牌|哪个牌|品牌|颜色|顏色|什么字|多少钱|价格|看到|是什么水|这是什么")
_MEASUREMENT = re.compile(
    r"(?:(?:净含量|淨含量|容量|规格)\s*[:：为是]?\s*)?(?:大约|大概|约为?|估计有?)?"
    r"(?:\d+(?:\.\d+)?|[一二三四五六七八九十百千万零两半点]+)\s*(?:毫升|公升|升|ml|l(?![a-z]))"
    r"(?:装)?(?:的)?", re.I
)
_UNCLEAR = "我没看清净含量，请把标着净含量的那一行靠近镜头。"


def _asks_volume(prompt):
    phrase = "".join(unicodedata.normalize("NFKC", prompt).split())
    if re.search(r"没问|没让|不是问|不想听|不关心|别[再说提]|不要|总说|总是|一直说|不用|为什么.{0,5}说"
                 r"|存储|内存|电池|硬盘|磁盘|空间|数据|充电宝", phrase):
        return False
    return bool(_LABEL_QUESTION.search(phrase))


def conversational(phrase):
    """Only clear, self-contained voice turns bypass the shared scene."""
    return bool(re.fullmatch(
        r"(?:(?:你好|您好|嗨|哈喽|早安|在吗|你好呀|谢谢你?|不客气|没事了|我们聊聊|换个话题|你叫什么名字)"
        r"|(?:请|你能|能不能)?(?:给我|帮我|跟我)?(?:讲|说|来)(?:一?个|一段)?(?:笑话|故事)"
        r"|[零一二两三四五六七八九十百\d]+(?:加|减|乘以?|除以?|[+*/])"
        r"[零一二两三四五六七八九十百\d]+(?:等于|是)?(?:多少|几))"
        r"(?:啊|呀|呢|吧|吗)?", phrase, re.I))


def _point(frame):
    point = frame.get("point_x"), frame.get("point_y")
    if all(type(v) in (float, int) and 0 <= v <= 1 for v in point):
        return list(point)


def _target_labels(frame, prompt, *, mirrored):
    labels = frame.get("volume_labels")
    point = _point(frame)
    sides = set(re.findall(r"([左右])(?:边|邊|面|侧|側|手|瓶|那|这)", prompt))
    if len(sides) > 1 or (not point and ("point_x" in frame or "point_y" in frame or "指" in prompt)):
        return None
    if not point and not sides:
        return labels
    # The preview can be mirrored. Device-provided coordinates are already in capture space.
    choose_left = ("左" in sides) != mirrored
    boxes = frame.get("label_regions")
    if not (isinstance(labels, list) and isinstance(boxes, list) and 0 < len(labels) == len(boxes) <= 4):
        return None
    selected = []
    for label, box in zip(labels, boxes):
        if (not isinstance(box, (tuple, list)) or len(box) != 4 or
                not all(type(v) in (float, int) and 0 <= v <= 1 for v in box)):
            return None
        left, top, right, bottom = box
        if not (0 < right - left <= .65 and 0 < bottom - top <= .3):
            return None
        if sides and (right > .5 if choose_left else left < .5):
            continue
        # A marker identifies a label only near that label, never by nearest neighbour.
        if not point or (left - .04 <= point[0] <= right + .04 and top - .04 <= point[1] <= bottom + .04):
            selected.append(label)
    return selected


def _volume_answer(labels):
    """Accept only a single consistent reading from the requested frame."""
    if not isinstance(labels, list) or not 1 <= len(labels) <= 4:
        return _UNCLEAR
    values = set()
    for label in labels:
        if not isinstance(label, str) or len(label) > 20:
            return _UNCLEAR
        text = "".join(unicodedata.normalize("NFKC", label).lower().split())
        match = re.fullmatch(r"(?:(?:净含量|淨含量|容量):?)?([0-9]{1,5}(?:\.[0-9]{1,4})?)_?(毫升|ml|升|公升|l)", text)
        if not match:
            return _UNCLEAR
        ml = Decimal(match[1]) * (1 if match[2] in ("毫升", "ml") else 1000)
        if not 0 < ml <= 100000:
            return _UNCLEAR
        values.add(ml)
    if len(values) != 1:
        return _UNCLEAR
    ml = values.pop()
    liters = f"{(ml / 1000).normalize():f} 升，也就是 " if ml >= 1000 else ""
    return f"标签上写的是 {liters}{ml.normalize():f} 毫升。"


def _grounded_description(summary):
    # Suppress a guessed quantity without discarding the object it modifies.
    normalized = unicodedata.normalize("NFKC", summary)
    if not _MEASUREMENT.search(normalized) and not re.search("净含量|淨含量|容量", normalized):
        return summary
    clean = _MEASUREMENT.sub("", normalized)
    clean = re.sub(r'(?:、|和|及|与)?[“「"‘(]\s*[”」"’)]', "", clean)
    clean = re.sub(r"(?<=有)[、和及与](?=“)", "", clean)
    pieces = []
    for clause in re.split(r"(?<=[，,。！!？?\n])", clean):
        core = clause.strip(" ,，。！!？?\n")
        if not core or re.fullmatch(r"(?:看起来|似乎|可能|应该|大概|约)?(?:是|像|为|有)?(?:左右)?", core):
            continue
        if re.search(r"(?:净含量|淨含量|容量)", core) and re.search(r"不清|没看清|不知道|不确定|无法|看不出", core):
            continue
        pieces.append(clause)
    if not pieces:
        return ""
    return "".join(pieces).strip().rstrip("，,") + ("。" if pieces[-1].endswith(("，", ",")) else "")


async def observe(router, image, words, evidence):
    """Local-only inference. The audit parent contains no image, query, or reply."""
    conf = router.settings.runtime()
    conf.update(ollama_model=os.getenv("FAIRY_CAMERA_MODEL") or "qwen3-vl:4b-instruct",
                local_max_output_tokens=min(384, conf["local_max_output_tokens"]))
    with router.db.tx() as s:
        epoch = embodiment.require_active(s)
        job = router.db.add(s, "owner", "vision_observation", {}, "pending")
    context = {"entries": [], "attachment": {"format":"camera", "image":image, **evidence}}
    outcome = "discarded"
    try:
        result, _, _ = await router.local(job.id, words, context, conf, {}, reason="live_vision")
        if result.outcome != "answered" or not result.reply.strip():
            fail(422, "camera_analysis_failed")
        with router.db.sessions() as s:
            if embodiment.require_active(s) != epoch or router.settings.record(s).revision != conf["revision"]:
                fail(409, "camera_source_changed")
        outcome = "completed"
        return result.reply.strip()[:900]
    except (HTTPException, asyncio.CancelledError):
        raise
    except Exception:
        fail(503, "camera_analysis_failed")
    finally:
        with router.db.tx() as s:
            s.get(Record, job.id).status = outcome


class Scene:
    def __init__(self, call):
        self.call = call
        self.generation = 0
        self.lens = ""
        self.mode = "once"
        self.history = deque(maxlen=4)
        self.monitor = self.inference = self.deadline = None
        self.frame = None
        self.last_comment = -100.0
        self.last_digest = None
        self.speakers = {}

    def description(self):
        return self.source + " · " + {"quiet":"安静陪看", "active":"主动交流",
                                     "once":"按次观察", "natural":"视频陪看"}[self.mode]

    @property
    def source(self):
        return {"front":"iPhone 前置镜头","back":"iPhone 后置镜头"}.get(self.lens, "通话镜头")

    def latest(self):
        while self.history and monotonic() - self.history[0]["at"] > 180:
            self.history.popleft()
        return self.history[-1] if self.history else None

    def close(self):
        self.stop_watch()
        self.history.clear()
        self.call.camera_enabled = False
        self.speakers.clear()

    def stop_watch(self):
        self.mode = "once"
        for job in (self.monitor, self.inference, self.deadline):
            if job and job is not asyncio.current_task():
                job.cancel()
        self.monitor = self.inference = self.deadline = None
        self.last_digest = None

    async def expire(self, generation):
        if generation == self.generation and not self.call.closed:
            playing = (self.call.playback or {}).get("item_id") in self.speakers
            stop = self.call._stop_playback() if playing else None
            if self.mode == "natural":
                self.call.camera_enabled = False
                self.history.clear()
            self.stop_watch()
            if stop:
                await self.call.send(stop)
                if self.call.state == "speaking":
                    await self.call._set_state("idle")
            await self.call.send({"type":"watch_end", "generation":generation})

    async def configure(self, msg):
        new = msg.get("generation", 0)
        watch = msg.get("watch", "once")
        lens = msg.get("lens")
        if (type(new) is not int or new < 0 or (self.generation and new <= self.generation)
                or watch not in ("once","quiet","active","natural")
                or (new and lens not in ("front","back") and msg.get("enabled"))
                or (not new and watch != "once")):
            return
        self.stop_watch()
        c = self.call
        self.generation, self.lens = new, lens
        c.camera_enabled = msg.get("enabled") is True
        if not c.camera_enabled:
            self.history.clear()
        if c.frame_request and not c.frame_request[1].done():
            c.frame_request[1].set_result(None)
        if self.frame and not self.frame[1].done():
            self.frame[1].cancel()
        if c.turn_task in self.speakers or (c.playback or {}).get("item_id") in self.speakers:
            await c.interrupt()
        if not c.closed and new == self.generation and c.camera_enabled and watch != "once":
            self.mode = watch
            self.monitor = asyncio.create_task(self._monitor(new))
            if watch != "natural":
                loop = asyncio.get_running_loop()
                self.deadline = loop.call_later(300, lambda: asyncio.create_task(self.expire(new)))

    def receive(self, msg):
        if not self.frame or msg.get("generation") != self.generation or msg.get("id") != self.frame[0]:
            return
        future = self.frame[1]
        if future.done():
            return
        age = msg.get("age_ms", 0)
        if type(age) is not int or not 0 <= age <= 2000:
            future.set_result(None)
        else:
            future.set_result(msg)

    async def _request_frame(self, generation, *, ambient, read_label, timeout, describe=False):
        from .duplex import valid_camera_jpeg
        c = self.call
        if not c.camera_enabled or not generation or generation != self.generation or c.closed:
            fail(409, "camera_source_changed")
        future = asyncio.get_running_loop().create_future()
        request = uuid4().hex
        self.frame = request, future
        try:
            await c.send(dict(type="request_frame", id=request, generation=generation,
                              **({"read_label": True, "label_regions": True, "describe": describe} if read_label else {}),
                              watch=self.mode if ambient else "once"))
            msg = await asyncio.wait_for(future, timeout)
        except TimeoutError:
            fail(408, "camera_frame_unavailable")
        finally:
            if self.frame and self.frame[0] == request:
                self.frame = None
        if not msg or not valid_camera_jpeg(msg.get("jpeg")):
            fail(422, "camera_frame_unavailable")
        if c.closed or generation != self.generation or not c.camera_enabled:
            raise asyncio.CancelledError
        return msg

    async def read(self, prompt, *, ambient=False):
        c, generation = self.call, self.generation
        if not ambient and self.inference:
            self.inference.cancel()
        started = monotonic()
        read_label = not ambient and self.mode == "natural" and _asks_volume(prompt)
        describe = bool(read_label and _DESCRIPTION.search(prompt))
        budget = min(5, c.camera_timeout)
        msg = await self._request_frame(generation, ambient=ambient, read_label=read_label,
                                        timeout=budget, describe=describe)
        point = _point(msg)
        reading = None
        if read_label:
            # Only retry empty OCR. A retry may never switch to an unmarked or different target.
            remaining = budget - (monotonic() - started)
            if msg.get("volume_labels") in (None, []) and remaining >= 1.8:
                msg = await self._request_frame(generation, ambient=False, read_label=True,
                                                timeout=remaining, describe=describe)
                if point != _point(msg):
                    return _UNCLEAR
            with c.runtime.db.sessions() as session:
                embodiment.require_active(session)
            reading = _volume_answer(_target_labels(msg, prompt, mirrored=self.lens == "front"))
            if not describe:
                return reading
            prompt = "只说我问到的外观、文字或品牌，略过规格和数字。" + prompt
        evidence = {"name": self.source, "source": self.source}
        if point:
            evidence["point"] = point
        digest = hashlib.sha256(msg["jpeg"].encode()).digest(), evidence.get("point")
        if ambient and digest == self.last_digest:
            return
        prev = self.latest()
        if prev and (ambient or re.search("刚才|之前|这两|同一本|封底|那本|上一个|差别|对比", prompt)):
            evidence["past_observation"] = {"source":prev["source"], "summary":prev["summary"]}
        async with c.runtime.turn_gate:
            if generation != self.generation or not c.camera_enabled or monotonic() - started > 6:
                fail(409, "camera_source_changed")
            summary = _grounded_description(await c.runtime.see(msg["jpeg"], prompt, evidence))
            if (not summary and not ambient and not reading and not c.closed and c.camera_enabled
                    and generation == self.generation and monotonic() - started < 4):
                retry = "回答这个问题，保留物品名称和特征，省略包装规格和数字。" + prompt
                summary = _grounded_description(await c.runtime.see(msg["jpeg"], retry, evidence))
        if (c.closed or not c.camera_enabled or self.generation != generation or
                (ambient and (self.mode == "once" or not c.can_deliver()))):
            raise asyncio.CancelledError
        self.last_digest = digest
        if not summary:
            return None if ambient else reading or "我没看清你问的细节，能指给我看吗？"
        if ambient and re.fullmatch(r"(?:画面)?(?:没有|无)(?:明显|显著)?变化[。！! ]*", summary):
            return
        previous = (prev or {}).get("summary", "")
        self.history.append(dict(at=monotonic(), source=self.source, summary=summary[:300], generation=generation))
        if not ambient:
            return summary.rstrip("，,。 ") + "。" + reading if reading else summary
        if (self.mode in ("active", "natural") and monotonic()-self.last_comment >= 30 and
                SequenceMatcher(None, summary, previous).ratio() < 0.72 and
                not re.search("没有变化|无变化|不确定|看不清|没看清|无法判断", summary)):
            self.last_comment = monotonic()
            await self.reply(summary[:110], generation, started)

    async def reply(self, text, generation, started=None):
        if self.call.closed or generation != self.generation:
            return
        item = "visual-" + uuid4().hex
        self.speakers[item] = generation
        try:
            await self.call._deliver_reply(dict(id=item, reply=text, model_route={"provider":"local_vision"}),
                                           started if started is not None else monotonic(), 0)
        finally:
            self.speakers.pop(item, None)

    async def _monitor(self, generation):
        failures = 0
        while self.mode != "once" and self.generation == generation:
            if self.call.can_deliver() and not self.call.runtime.turn_gate.locked():
                self.inference = asyncio.create_task(self.read("用一句话说说眼前最明显的新事物或变化。"
                                                               "画面相近只答无变化。", ambient=True))
                try:
                    await self.inference
                    failures = 0
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                except Exception:
                    failures += 1
                    if failures >= 3:
                        await self.expire(generation)
                        return
                finally:
                    if self.generation == generation:
                        self.inference = None
            await asyncio.sleep(4)

    async def command(self, words):
        phrase = re.sub(r"[，。！？、,?！!\s]", "", words)
        if re.fullmatch("暂停陪看|先别看了|停止陪看|结束陪看|不用继续看了", phrase):
            await self.expire(self.generation)
            return "持续陪看已停止。"
        if re.fullmatch(r"(?:我没问|别再说|不要再说|不用说|你怎么(?:一直|总是)说)(?:净含量|容量)(?:了|啊|呢)?", phrase):
            return "好，我不再报这个了。"
        if re.fullmatch("(?:请|来)?(?:安静|主动)?陪我(?:一起)?看(?:看|一下|一会儿)?", phrase):
            if self.mode == "natural":
                return "我在看，你可以直接指给我。"
            await self.call.send(dict(type="watch_offer", generation=self.generation,
                                      watch="active" if "主动" in phrase else "quiet"))
            return "请在通话中确认陪看方式，随时可以暂停。"
        if re.search("Mac(?:那边|这边|端|的?镜头|的?摄像头)|电脑那边|你那边|外接摄像头", phrase, re.I):
            return "这里只共享了手机画面。要看我这边，请在识海里选择 Mac 的外接摄像头并确认观察一次。"
        if re.fullmatch("(?:帮我)?记住(?:这次|今天|刚才|我们一起看过).{0,28}", phrase):
            if not (prior := self.latest()):
                return "我还没有可以核对的画面摘要。"
            try:
                embodiment.propose(self.call.runtime.db, prior["summary"], prior["source"])
            except HTTPException as exc:
                if exc.detail != "memory_review_disabled":
                    raise
                return "记忆审阅已关闭，本次没有保存。"
            return "已放入识海的待确认经历，你可以编辑、确认或删除。"
        if re.search("之前|刚才|刚刚|上一个|上一[本张]", phrase) and not re.search("现在|对比|相比|差别|区别", phrase):
            if prior := self.latest():
                return "刚才通过" + prior["source"] + "看到的内容是，" + prior["summary"]
            return "这次通话里没有可核对的近期画面。"

    async def turn(self, text):
        started = monotonic()
        if self.mode == "natural":
            self.last_comment = started
        generation = self.generation
        task = asyncio.current_task()
        self.speakers[task] = generation
        try:
            result = await self.command(text)
            if not result:
                if "书" in text and bookstore.HOME_QUESTION.search(text):
                    summary = await self.read("只读封面，书名请写在《》内。看不清请直说，不推断主人是否有书。")
                    result, _ = bookstore.lookup(self.call.runtime.db, summary)
                    result = "通过" + self.source + "观察。" + result
                else:
                    result = await self.read(text)
            await self.reply(result, generation, started)
        finally:
            self.speakers.pop(task, None)


class CameraOnce(BaseModel):
    model_config = ConfigDict(extra="forbid")
    camera_id: str = Field(pattern="^[a-f0-9]{64}$")
    revision: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=500)


def register(api, owner, db, duplex, session_auth, authenticated):
    @api.get("/cognition/cameras", dependencies=[Depends(owner)])
    def cameras(response: Response):
        response.headers["Cache-Control"] = "no-store"
        with db.sessions() as s:
            embodiment.require_active(s)
            revision = desktop_control.require_available(s)
        return dict(**mac_bridge_camera.inventory(), revision=revision)

    @api.post("/cognition/cameras/once", dependencies=[Depends(owner)])
    async def camera_once(body: CameraOnce, response: Response, session=Depends(session_auth)):
        response.headers["Cache-Control"] = "no-store"
        def check():
            if session.get("web_session") and not authenticated(session["web_session"]):
                fail(401, "camera_session_expired")
            with db.sessions() as s:
                embodiment.require_active(s)
                desktop_control.require_available(s, body.revision)
        check()
        state = await asyncio.to_thread(mac_bridge_camera.inventory)
        if state["permission"] != "granted":
            fail(403, "camera_permission_required")
        device = next((item for item in state["cameras"] if item["id"] == body.camera_id), None)
        if not device:
            fail(409, "camera_offline")
        source = "Mac " + device["label"]
        raw = await asyncio.to_thread(mac_bridge_camera.capture, body.camera_id, check=check)
        async with duplex.turn_gate:
            check()
            reply = await duplex.see(base64.b64encode(raw).decode(), body.text, {"name":source, "source":source})
        check()
        final = await asyncio.to_thread(mac_bridge_camera.inventory)
        if final["permission"] != "granted" or device not in final["cameras"]:
            fail(409, "camera_source_changed")
        check()
        return dict(reply=reply, source=source)
