"""Select verified, owner-only life experiences. No free-form source text enters chat."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import timedelta
from typing import NamedTuple

from sqlalchemy import func, or_

from . import home, home_game, home_learning, home_library, home_life, home_media, home_spaces, initiative
from .home_storage import SENSITIVE
from .service import Service
from .store import Record


class _Line(NamedTuple):
    fact: str
    question: str = ""

    def render(self, temperament):
        if temperament == "quiet":
            return self.fact
        opening = "嘿，想跟你分享个小插曲。" if temperament == "playful" else ""
        return opening + self.fact + self.question


def _settings(s):
    prefs, host = home.preferences(s)
    if prefs.enabled and prefs.autonomous and prefs.daily_limit and host == home.machine_id():
        return prefs


def _usable(row, suppressed):
    if not row or row.id in suppressed or row.scope != "owner":
        return False
    data = json.loads(row.payload)
    return (
        data.get("space", "life") == "life" and not initiative._private(data)
        and not data.get("hidden_roles") and not data.get("hidden") and data.get("visibility") != "hidden"
        and isinstance(data.get("quality", {}), dict) and Service(None).source_eligible(row)
    )


def _game(row, data):
    # Replay the local board instead of quoting a user-editable summary or best score.
    game = data.get("game")
    if (data.get("verification") != "game_finished" or not isinstance(game, dict)
            or game.get("strategy") not in ("greedy", "lookahead")):
        return None
    result = home_game.play(row.id, preferred=game["strategy"])
    if any(game.get(k) != result[k] for k in ("score", "strategy", "moves", "trace", "start", "finish")):
        return None
    scores = result["lesson"]["scores"]
    greedy, lookahead = scores["greedy"], scores["lookahead"]
    if greedy == lookahead:
        return _Line(f"我在消星棋里试了两种走法。同一个开局，先消最大块和多看一步都拿了 {greedy} 分。")
    return _Line(
        f"我用同一个开局试了两种消星棋走法。先消最大块得了 {greedy} 分，"
        f"多看一步得了 {lookahead} 分，差了 {abs(greedy - lookahead)} 分！"
    )


def _playback(prefs, data):
    kind = data["activity"]
    media = data.get("media")
    if (not prefs.desktop_enabled or data.get("verification") != "playback_progress_verified"
            or not isinstance(media, dict) or media.get("state") != "progress"):
        return None
    start, end = media.get("start"), media.get("end")
    if not all(type(n) in (int, float) and 0 <= n < 3600000 for n in (start, end)):
        return None
    if end - start < 0.1:
        return None
    label = "音乐" if kind == "music" else "视频"
    return _Line(f"我挑了一段{label}试着播放。", f"你最近有喜欢的{label}吗？")


def _study(s, source, kind, refs, suppressed):
    lesson = home_learning._derived(s, "home_learning", refs[-1])
    if not _usable(lesson, suppressed) or lesson.status != "active":
        return None
    info = json.loads(lesson.payload)
    quote = info.get("excerpt")
    if (info.get("version") != source.get("version") or info.get("source_ids") != [refs[-1]]
            or type(info.get("checks")) is not int or info["checks"] < 1
            or not isinstance(quote, str) or not quote or quote not in source["text"]
            or SENSITIVE.search(quote) or initiative.SENSITIVE.search(quote)):
        return None
    refs.append(lesson.id)
    label = {"read": "书架上的资料", "music": "一段音频的转写", "video": "一段视频的取样文字"}[kind]
    return _Line(f"我整理了{label}，还回到原文核对了一处摘录。", "提炼要点和整理结构，你喜欢哪种读法？")


def _reading(source, media):
    if not isinstance(media, dict) or media.get("state") != "reading":
        return None
    start, end = media.get("start"), media.get("end")
    if (media.get("version") != source["sha256"] or media.get("total") != len(source["text"])
            or type(start) is not int or type(end) is not int or not 0 <= start < end <= media["total"]):
        return None
    if SENSITIVE.search(source["text"][start:end]) or initiative.SENSITIVE.search(source["text"][start:end]):
        return None
    return _Line(f"我从书架上挑了一份资料，读到第 {end} 字了。", "你读书的时候喜欢边读边记吗？")


def _story(s, row, prefs, feedback, suppressed):
    if not _usable(row, suppressed) or row.kind != "home_activity" or row.status != "completed":
        return None
    data = json.loads(row.payload)
    kind, action = data.get("activity"), data.get("action")
    if (data.get("autonomous") is not True or kind not in prefs.activities
            or not prefs.interests.get(kind, 3) or feedback.get(kind, 0) < 0):
        return None
    refs = [row.id]
    if kind == "game" and action == "start" and not data.get("source_ids"):
        return _game(row, data), refs
    key = data.get("source")
    if (kind not in ("read", "music", "video") or not isinstance(key, str)
            or not re.fullmatch("[0-9a-f]{64}", key)):
        return None
    excluded, ratings = home_media._library_state(s, [key])
    if excluded or ratings.get(key) == -1:
        return None
    tools = home_spaces.policy(s, "life")["tools"]
    if not {"import", "search"}.issubset(tools):
        return None
    # Playback only records a file key. Require an existing, revocable index
    # version rather than scanning the filesystem under the writer lock.
    latest = home_library.source_revision(s, "life", key)
    if not latest or latest.status != "active":
        return None
    material = s.get(Record, latest.id)
    if not _usable(material, suppressed) or material.kind != "home_knowledge" or material.status != "active":
        return None
    source = json.loads(material.payload)
    if (source.get("source_type") != kind or source.get("source_key") != key
            or not isinstance(source.get("title"), str)
            or not isinstance(source.get("text"), str) or not source["text"]
            or source.get("sha256") != hashlib.sha256(source["text"].encode()).hexdigest()
            or SENSITIVE.search(source.get("title", "")) or initiative.SENSITIVE.search(source.get("title", ""))):
        return None
    refs.append(material.id)
    if action == "start" and kind in ("music", "video"):
        if data.get("source_ids") or material.created_at > row.created_at:
            return None
        return _playback(prefs, data), refs
    if data.get("source_ids") != [material.id]:
        return None
    if action == "start" and kind == "read" and data.get("verification") == "text_extracted":
        return _reading(source, data.get("media")), refs
    if (action == "explore" and prefs.auto_learn and "learn" in tools
            and data.get("verification") == "source_indexed"):
        return _study(s, source, kind, refs, suppressed), refs
    return None


def suggest(s, current, suppressed):
    """Choose from one day of voluntary activity, without making a reservation."""
    prefs = _settings(s)
    if not prefs:
        return None
    recent = home._rows("home_activity", "completed").where(
        func.coalesce(initiative.DATA["space"].astext, "life") == "life",
        initiative.DATA["autonomous"].astext == "true",
        Record.created_at >= (current - timedelta(days=1)).isoformat(),
        Record.created_at <= current.isoformat(),
    ).limit(48)
    rows = s.scalars(recent).all()
    if not rows:
        return None
    feedback = home._feedback(s)
    state, _ = home_life._state(s, current, feedback)
    if state["mood"]["score"] <= -12:
        return None
    due = {g["activity"] for g in state["goals"] if g["status"] == "active"}

    def score(row):
        data = json.loads(row.payload)
        name = data.get("activity")
        if name not in prefs.activities:
            return -1
        return (prefs.interests.get(name, 3) + feedback.get(name, 0)
                + int(name in due) + int(data.get("action") == "explore")
                + int(data.get("decided_by") == "local_model"))

    for row in sorted(rows, key=score, reverse=True):
        key = "life_share:" + row.id
        if not initiative._unused(s, key):
            continue
        story = _story(s, row, prefs, feedback, suppressed)
        if story and story[0]:
            body, refs = story
            reply = body.render(prefs.temperament)
            repeated = initiative._records(
                "turn", Record.created_at >= (current - timedelta(days=7)).isoformat(),
                or_(initiative.DATA["model_route"]["trigger"].astext == "life_share",
                    initiative.DATA["model_route"]["provider"].astext == "home"),
                initiative.DATA["reply"].astext == reply,
            ).with_only_columns(Record.id).limit(1)
            if s.scalar(repeated):
                continue
            return dict(key=key, trigger="life_share", source_id=row.id, refs=refs,
                        reason="我想跟你分享一件在家里自己做的事。", reply=reply)
    return None


def live(s, data, suppressed):
    """Check current consent and the same receipt, independent of subsequent mood or ranking."""
    route = data.get("model_route") or {}
    rid = route.get("source_id")
    saved = data.get("source_ids") or []
    if route.get("trigger") != "life_share" or not isinstance(rid, str) or rid not in saved:
        return False
    prefs = _settings(s)
    if not prefs:
        return False
    story = _story(s, s.get(Record, rid), prefs, home._feedback(s), suppressed)
    if not story or not story[0] or not all(ref in saved for ref in story[1]):
        return False
    return any(story[0].render(style) == data.get("reply") for style in ("playful", "quiet", "curious"))
