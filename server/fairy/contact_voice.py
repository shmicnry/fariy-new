"""Optional local discretion. The background job receives no text from the conversation."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import timedelta

import httpx

from . import home, home_intent, initiative
from .home_policy import STYLES
from .model_settings import ModelConfig
from .store import Record


_REASONS = {"life_share": "有一件验证过的生活经历", "open_loop": "有个之前约好再聊的话题",
            "todo_plan": "今天有多项待办，可以帮忙理顺时间", "todo_followup": "可以询问待办进展",
            "relationship_gap": "隔了一段时间没聊了"}
# The model can write a neutral invitation, never introduce a new claim or a tool request.
_INVITATION = re.compile(
    r"(?:你|我们)?(?:现在|这会儿|最近|今天)?(?:还|也)?(?:想|愿意|方便|要不要|想不想|有没有兴趣)"
    r"(?:和我|跟我|一起)?(?:再|接着|继续)?(?:聊聊|说说|聊一聊|聊一下|接着聊|说一说)"
    r"(?:这件事|近况|最近的事|进展|你的想法|这个话题|下一步)?(?:吗|么|呢|呀|啊)?[？?]"
)


def _decide(url, model, signals):
    payload = {
        "model": model, "think": False, "stream": False,
        "options": {"temperature": 0.6, "num_predict": 80},
        "format": {"type": "object", "required": ["decision", "question"], "additionalProperties": False,
                   "properties": {"decision": {"type": "string", "enum": ["speak", "wait"]},
                                  "question": {"type": "string", "maxLength": 32}}},
        "messages": [
            {"role": "system", "content": (
                "你是 Fairy。结合性格、心情和话题，决定这一次要不要主动开口。想保留给自己就选 wait，"
                "想联系就选 speak。没有次数任务。允许改写邀请时，可以写一句简短的中文问句，"
                "例如「你现在想聊聊吗？」。不要写事实、姓名、请求或指令。其余情况 question 留空。")},
            {"role": "user", "content": json.dumps(signals, ensure_ascii=False)},
        ],
    }
    try:
        result = home_intent.ask_local(url, payload)
    except (ValueError, KeyError, IndexError, TypeError, RecursionError, httpx.HTTPError):
        return True, ""
    if not isinstance(result, dict) or result.keys() != {"decision", "question"}:
        return True, ""
    if result["decision"] == "wait":
        return False, ""
    question = result["question"]
    if (result["decision"] == "speak" and isinstance(question, str)
            and len(question) <= 32 and _INVITATION.fullmatch(question)):
        return True, question
    return True, ""


class LocalVoice:
    """One outstanding choice per worker. The next tick must derive the same eligible offer."""

    def __init__(self, submit):
        self.submit = submit
        self.pending = self.deferred = None

    def consider(self, s, current, owner, item):
        trigger = item["trigger"]
        if trigger not in _REASONS:
            return True
        prefs, host = home.preferences(s)
        if not (prefs.enabled and prefs.autonomous and prefs.local_choice and host == home.machine_id()):
            return True
        cfg = s.scalar(initiative._records("model_config", Record.status == "active"))
        settings = json.loads(cfg.payload) if cfg else {}
        model = settings.get("ollama_model")
        if not isinstance(model, str) or not model or model.endswith((":cloud", "-cloud")):
            return True
        try:
            url = ModelConfig.local_url(settings["ollama_base_url"])
        except (KeyError, ValueError, TypeError):
            return True

        from . import home_life

        state, _ = home_life._state(s, current, home._feedback(s))
        mood = state["mood"]["score"]
        closing = next((phrase for phrase in ("这件事后来有新进展吗？", "最近过得怎么样？")
                        if trigger != "life_share" and item["reply"].endswith(phrase)), "")
        signals = {"性格": STYLES[prefs.temperament], "话题": _REASONS[trigger],
                   "心情": "低落" if mood <= -12 else "轻快" if mood >= 12 else "平稳",
                   "允许改写邀请": bool(closing)}
        # Bind results to one proposal without retaining its content in the worker.
        key = hashlib.sha256(json.dumps(
            [owner.id, item, signals, model, url, prefs.revision, cfg.revision], sort_keys=True
        ).encode()).digest()
        if self.deferred and self.deferred[0] == key and current < self.deferred[1]:
            return False
        if self.pending:
            previous, started, future = self.pending
            if not future.done():
                return False
            self.pending = None
            if previous == key and timedelta(0) <= current - started < timedelta(minutes=5):
                speak, question = future.result()
                if not speak:
                    self.deferred = (key, current + timedelta(hours=4))
                    return False
                if question and closing:
                    item["reply"] = item["reply"].removesuffix(closing) + question
                return True
        # submit() only queues work. No database session or user identifiers cross threads.
        self.pending = (key, current, self.submit(_decide, url, model, signals))
        return False
