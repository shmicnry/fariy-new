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


class _Angle(NamedTuple):
    """A checkable observation and three ways of thinking about it."""
    focus: str
    fact: str
    curious: str
    playful: str
    quiet: str

    def render(self, temperament):
        return self.fact + getattr(self, temperament)

    def repeated(self, replies):
        thoughts = (self.curious, self.playful, self.quiet)
        return any(reply.endswith(thoughts) for reply in replies)


class _Line(NamedTuple):
    fact: str
    question: str = ""
    angles: tuple[_Angle, ...] = ()
    milestone: str = ""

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
        fact = f"我在消星棋里试了两种走法。同一个开局，先消最大块和多看一步都拿了 {greedy} 分。"
    else:
        fact = (f"我用同一个开局试了两种消星棋走法。先消最大块得了 {greedy} 分，"
                f"多看一步得了 {lookahead} 分，差了 {abs(greedy - lookahead)} 分！")
    score = result["score"]
    largest = max(move[2] for move in result["trace"])
    return _Line(fact, angles=(
        _Angle("discover", fact,
               "我很好奇，换个开局，这两种走法的分差会怎么变？",
               "再换一盘，我可不敢押哪种走法分高了。", "一盘还看不出哪种走法更稳。"),
        _Angle("practice", f"这盘消星棋我走了 {result['moves']} 步，拿到 {score} 分。",
               "我想回头看看，哪一步最影响后面的局面。", "我有点不服气，还想找找能不能少走一步。",
               "想把前几步再琢磨一遍。"),
        _Angle("interest", f"这盘消星棋我拿了 {score} 分，最多一次消了 {largest} 颗星。",
               "如果是你，会先消掉眼前这一大块，还是留着等它们连成更大的一片？",
               "一大片凑在一起，我就有点舍不得点了。你会留着攒更大的吗？", "我挺喜欢把小块拼成一大片。"),
    ))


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
    fact = f"我挑了一段{label}试着播放。"
    if kind == "music":
        choices = (
            _Angle("interest", fact, "选歌的时候，你先听旋律还是先看歌词？",
                   "要是能一起点歌，我想把下一首留给你挑。", "这会儿想找首舒缓的曲子。"),
            _Angle("practice", fact, "我想试试按心情来选曲子。你平时怎么挑？",
                   "我想给不同的心情各挑一首歌。先从开心的选起怎么样？", "想慢慢攒一份自己的歌单。"),
        )
    else:
        choices = (
            _Angle("interest", fact, "一段视频的开头，怎样才能让你想接着看？",
                   "要是只给开头十秒钟，你会被什么样的画面留住？", "我对开场怎么讲故事有点好奇。"),
            _Angle("practice", fact, "我想试试边看边记下一个问题。你看视频会暂停做笔记吗？",
                   "我想给自己出道题，能不能用一句话讲清一段视频？", "想试试每次只记一个要点。"),
        )
    return _Line(fact, f"你最近有喜欢的{label}吗？", choices)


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
    fact = f"我整理了{label}，还回到原文核对了一处摘录。"
    angles = (
        _Angle("practice", fact, "我想试试先合上资料，凭记忆讲一遍，再看看漏了什么。",
               "想考考自己，遮住摘录还能讲出重点吗？", "下次想试试不看笔记复述。"),
        _Angle("discover", fact, "你整理资料的时候，会先找一句关键的话，还是先理清整篇的结构？",
               "我有点纠结，先画张图，还是先挑一句最想记住的话？", "想把这句放回上下文再读一遍。"),
    )
    # question_fields returns a fixed prompt only after re-deriving it from this version.
    prompt = home_learning.question_fields(source, info).get("self_question")
    if prompt:
        angles += (_Angle("question", fact, "我给自己留了个问题。" + prompt,
                          "偷偷给自己出了道小考题。" + prompt, "我想再核对一下。" + prompt),)
    return _Line(fact, "提炼要点和整理结构，你喜欢哪种读法？", angles)


def _reading(source, media):
    if not isinstance(media, dict) or media.get("state") != "reading":
        return None
    start, end = media.get("start"), media.get("end")
    if (media.get("version") != source["sha256"] or media.get("total") != len(source["text"])
            or type(start) is not int or type(end) is not int or not 0 <= start < end <= media["total"]):
        return None
    if SENSITIVE.search(source["text"][start:end]) or initiative.SENSITIVE.search(source["text"][start:end]):
        return None
    fact = f"我从书架上挑了一份资料，读到第 {end} 字了。"
    milestone = ""
    if start and end == media["total"]:
        milestone = "我接着上次的书签，读到了这份资料的末尾。"
    elif start and 2 * start < media["total"] <= 2 * end:
        milestone = "我接着上次的书签读，这份资料已经读到一半了。"
    lead = milestone or f"我从书架上挑了份资料，这次读了 {end - start} 个字。"
    return _Line(fact, "你读书的时候喜欢边读边记吗？", (
        _Angle("discover", lead, "我有点好奇，你读到想不通的地方，会停下来查，还是先往后读？",
               "碰到想不通的地方，你是先翻答案派，还是先猜一猜派？", "我想留点时间慢慢消化。"),
        _Angle("practice", lead, "我想试试每读一段，就给自己留一个问题。你平时怎么做笔记？",
               "想跟自己打个赌，明天还能记住几个要点呢？", "我想把读到的东西用自己的话再讲一遍。"),
        _Angle("interest", lead, "我喜欢留个书签，隔一会儿再回来看。你喜欢一口气读，还是分几次？",
               "我有点想接着翻书了。你也会忍不住多读几页吗？", "这样安安静静读一会儿，挺好。"),
    ), milestone)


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


_REASONS = {
    "question": "核对过原文后，我还想把这个问题想清楚。",
    "practice": "我想聊聊这次尝试之后，还可以怎么练。",
    "interest": "这是我感兴趣的事，想听听你的看法。",
    "discover": "有个细节挺有意思，我还想再琢磨琢磨。",
}


def _recent_shares(s, current):
    """Include direct answers as well as contact attempts. Do not reread old materials."""
    data = initiative.DATA
    recent = initiative._records(
        "turn", Record.created_at >= (current - timedelta(days=7)).isoformat(),
        Record.created_at <= current.isoformat(),
        or_(data["model_route"]["trigger"].astext == "life_share",
            data["model_route"]["provider"].astext == "home"),
    ).with_only_columns(data["source_ids"], data["model_route"]["source_id"].astext,
                        func.left(data["reply"].astext, 256))
    by_source, replies = {}, set()
    for sources, rid, reply in s.execute(recent):
        for ref in [rid, *(sources if isinstance(sources, list) else [])]:
            if isinstance(ref, str):
                by_source.setdefault(ref, set()).add(reply or "")
        if reply:
            replies.add(reply)
    return by_source, replies


def _adaptive(line, refs, data, prefs, state, due, history):
    seen, replies = history
    if refs[0] in seen:
        return None
    for source in refs[1:]:
        if source in seen and (not line.milestone or any(r.startswith(line.milestone) for r in seen[source])):
            return None
    kind = data["activity"]
    style = prefs.temperament
    trait = state["traits"][kind]
    interest = prefs.interests.get(kind, 3) + trait["feedback"]
    habit = trait["score"] >= 10 and state["personality"]["persistence"]["score"] >= 10
    eager = state["mood"]["score"] >= 12
    curious = any(a.focus == "question" for a in line.angles)
    # A playback receipt is weak evidence. A checked question, an active goal
    # or sustained practice is a stronger reason to start a conversation.
    strength = interest + eager + curious + (kind in due or habit) + (style == "curious" and kind == "read")
    playback = data.get("verification") == "playback_progress_verified"
    if interest <= 1 or strength < 4 + playback + (style == "quiet"):
        return None

    if kind in due or habit or style == "quiet":
        order = ("question", "practice", "discover", "interest")
    elif eager and (interest >= 4 or style == "playful"):
        order = ("question", "interest", "discover", "practice")
    else:
        order = ("question", "discover", "practice", "interest")
    # Match the thought across all three styles. A new board can produce a new
    # observation, but changing tone alone should never recycle the same question.
    for angle in sorted(line.angles, key=lambda a: order.index(a.focus)):
        if not angle.repeated(replies):
            return angle.render(style), _REASONS[angle.focus]
    return None


def suggest(s, current, suppressed, *, adaptive=False):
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
    history = _recent_shares(s, current) if adaptive else None

    def score(row):
        data = json.loads(row.payload)
        name = data.get("activity")
        if name not in prefs.activities:
            return -1
        value = (prefs.interests.get(name, 3) + feedback.get(name, 0)
                 + int(name in due) + int(data.get("action") == "explore")
                 + int(data.get("decided_by") == "local_model"))
        if adaptive:
            preferred = {"playful": "game", "quiet": "music", "curious": "read"}[prefs.temperament]
            value += (preferred == name) + (state["traits"].get(name, {}).get("score", 0) >= 10)
        return value

    for row in sorted(rows, key=score, reverse=True):
        key = "life_share:" + row.id
        if not initiative._unused(s, key):
            continue
        story = _story(s, row, prefs, feedback, suppressed)
        if story and story[0]:
            body, refs = story
            if adaptive:
                choice = _adaptive(body, refs, json.loads(row.payload), prefs, state, due, history)
                if not choice:
                    continue
                reply, reason = choice
                return dict(key=key, trigger="life_share", source_id=row.id, refs=refs,
                            reason=reason, reply=reply)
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
    body = story[0]
    return any(line.render(style) == data.get("reply") for line in (body, *body.angles)
               for style in ("playful", "quiet", "curious"))
