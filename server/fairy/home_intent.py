"""Let the local model express a preference among already eligible options, never an action."""

from __future__ import annotations

import json

import httpx
from sqlalchemy import select

from .home_policy import LABELS, STYLES
from .model_settings import ModelConfig
from .store import Record

# A wish is private diary text. It is never an instruction, notification or tool parameter.
WISHES = {
    "game": ("我想比较两种消星棋走法。", "想轻松玩一局消星棋。", "我想看看这局能拿多少分。"),
    "read": ("我想在书房里找点新东西读。", "想安静读一会儿。", "我想从书里找个有趣的问题。"),
    "music": ("我想听首歌换换心情。", "想听听家里的音乐。"),
    "video": ("我想找段视频放松一下。", "想换一种方式学点东西，看看视频。"),
    "douyin": ("我想逛逛抖音找点灵感。", "想看看抖音有什么新鲜事。"),
}


def checked_choice(result, names):
    if not isinstance(result, dict) or result.keys() != {"activity", "wish"}:
        return None
    name = result["activity"]
    if not isinstance(name, str) or name not in names or name not in WISHES:
        return None
    # Never turn model-generated history, claims or requests into a personal experience.
    wish = result["wish"]
    return {"activity": name, "wish": wish if wish in WISHES[name] else ""}


def valid(result, names):
    choice = checked_choice(result, names)
    return bool(choice and choice["wish"])


def ask_local(url, payload):
    with (
        httpx.Client(timeout=8, follow_redirects=False, trust_env=False) as client,
        client.stream("POST", url + "/api/chat", json=payload) as response,
    ):
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes():
            body.extend(chunk)
            if len(body) > 32768:
                return None
    return json.loads(json.loads(body)["message"]["content"])


def prefer(db, prefs, options, recent):
    """Only coarse categories, scores, and styles leave this function. No titles or raw materials."""
    if not prefs.local_choice or not options:
        return None
    with db.sessions() as s:
        row = s.scalar(
            select(Record).where(
                Record.scope == "owner", Record.kind == "model_config", Record.status == "active"
            )
        )
        settings = json.loads(row.payload) if row else {}
    model = settings.get("ollama_model")
    if not model:
        return None
    names = [action.activity for score, action, _ in options]
    data = {
        "性格": STYLES[prefs.temperament],
        "可选活动": [
            {
                "activity": action.activity,
                "内容": LABELS[action.activity],
                "兴趣分": score,
                "可选心愿": WISHES[action.activity],
            }
            for score, action, _ in options
        ],
        "最近活动": [LABELS[item["activity"]] for item in recent[:3]],
    }
    payload = {
        "model": model,
        "stream": False,
        "think": False,
        "options": {"temperature": 0.65, "num_predict": 96},
        "format": {
            "type": "object",
            "additionalProperties": False,
            "required": ["activity", "wish"],
            "properties": {
                "activity": {"type": "string", "enum": names},
                "wish": {"type": "string", "enum": [wish for name in names for wish in WISHES[name]]},
            },
        },
        "messages": [
            {
                "role": "system",
                "content": "你是 Fairy。现在是空闲时间。结合兴趣分和近期经历，选一件自己想做的事。从该活动的可选心愿中挑出一句原文。只输出指定 JSON。",
            },
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
        ],
    }
    try:
        url = ModelConfig.local_url(settings["ollama_base_url"])
        answer = ask_local(url, payload)
    except (ValueError, KeyError, TypeError, httpx.HTTPError):
        return None
    return checked_choice(answer, names)
