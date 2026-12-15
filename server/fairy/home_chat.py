"""Only exact owner messages may start an action. Never execute a model or document reply."""

import json
import re

from fastapi import HTTPException
from sqlalchemy import func

from . import home_life, home_spaces, initiative
from .home import _history, check_enabled
from .home_commands import command
from .home_policy import STYLES, Action
from .service import Service
from .store import Record

COMMANDS = {
    "在家玩一局游戏": "game",
    "在家玩一局消星棋": "game",
    "在家看书": "read",
    "在家听歌": "music",
    "在家看视频": "video",
    "在家刷抖音": "douyin",
}


_SPACE_NAMES = {"生活": "life", "工作": "work", "研究": "research"}
_QUERY = re.compile(
    r"(?:请|帮我)?(?:查询|查一下|查|搜索)(?:我的|个人)?"
    r"(?:(生活|工作|研究)(?:空间)?(?:的)?)?知识库[ ：:，,]*(.{1,500})"
)


class SearchSources(dict):
    """Per-turn permission snapshot. Only the actual sources are stored in chat."""

    def __init__(self, hits, revision, policy, query, result, discovery):
        super().__init__((hit["id"], hit["revision"]) for hit in hits)
        self.home_revision = revision
        self.space = policy["space"]
        self.space_revision = policy["revision"]
        self.query = query
        self.gaps = result["gaps"]
        self.ambiguous = result["ambiguous"]
        self.discovery = discovery
        self.plan_id = None
        self.is_plan = False

    def authorized(self, s):
        try:
            settings = check_enabled(s)
        except HTTPException:
            return False
        if self.plan_id:
            from .home_gaps import _visible

            if not _visible(s, self.plan_id, self.space):
                return False
        policy = home_spaces.policy(s, self.space)
        return (settings.revision == self.home_revision and policy["revision"] == self.space_revision
                and policy["chat_search"])

    def observe(self, service, s, turn_id):
        from .home_gaps import enabled_revision, observe

        if (self.discovery is not None and self.gaps and not self.ambiguous
                and self.discovery == enabled_revision(s, self.space)):
            observe(service, s, self.query, {
                "space": self.space, "gaps": self.gaps, "ambiguous": False, "turn_id": turn_id,
            })


_PLAN = re.compile(r"(?:请|帮我)?调研(生活|工作|研究)?(?:空间)?知识库[ ：:，,]*(.*)", re.DOTALL)


def _rerun(home, turn_id):
    from .home_gaps import _visible

    missing = "本话题没有可复用的调研，请确认原消息和空间授权仍然有效。"
    with home.db.sessions() as s:
        current = s.get(Record, turn_id)
        sid = json.loads(current.payload).get("session_id") or "legacy"
        plan = s.scalar(initiative._chat_turns(sid).where(
            initiative.DATA["model_route"]["research_plan"].as_boolean().is_(True),
            Record.created_at < current.created_at,
        ).limit(1))
        if not plan:
            return missing, {}
        request = _PLAN.fullmatch(json.loads(plan.payload)["text"].strip().rstrip("。！？?!"))
        if not request or not _visible(s, plan.id, _SPACE_NAMES[request[1] or "生活"]):
            return missing, {}
        origin, version = plan.id, plan.revision
    answer, refs = _lookup(home, request[1] or "生活", request[2], report=True)
    if isinstance(refs, SearchSources):
        refs.plan_id = origin
        refs[origin] = version
    return answer, refs


def _report(s, name, query, revision, policy):
    from . import home_compare, home_research

    questions = list(dict.fromkeys(q.strip() for q in re.split(r"[；;\n]", query) if q.strip()))
    if not 1 <= len(questions) <= 4 or any(len(q) > 120 or "知识库" in q for q in questions):
        return "请指定一个知识库，用分号分隔，最多 4 个问题，每题不超过 120 字。", {}
    lines, hits, versions = [f"【{name}空间】分题调研"], [], {}
    for index, question in enumerate(questions, 1):
        result = home_research.research(s, question, space=policy["space"], limit=3, distinct_sources=True)
        lines.append(f"\n{index}. {question}")
        if result["ambiguous"]:
            lines.append(result["gaps"][0])
            continue
        if result["hits"]:
            lines.append(result["answer"])
            if result["mode"] == "rag":
                topic = home_research._END.sub("", home_compare._normal(question).strip(" 。!?"))
                checked = home_compare._live_hits(s, policy["space"], result["hits"])
                comparisons = home_compare._compare(topic, checked)
                if len(result["hits"]) == 1:
                    lines.append("单一来源，尚缺独立佐证。")
                for group in comparisons:
                    status = "资料存在冲突，请核对原文" if group["status"] == "conflict" else "多份资料一致"
                    lines.append(f'所引资料中，{group["subject"]}的{group["field"]} · {status}。')
        for number, hit in enumerate(result["hits"], 1):
            if versions.setdefault(hit["id"], hit["revision"]) != hit["revision"]:
                return "调研期间资料已更新，请重新查询。", {}
            lines.append(f'[{number}] 《{hit["title"]}》第 {hit["version"]} 版，{hit["location"]}')
            hits.append(hit)
        lines.extend("缺少证据 · " + gap for gap in result["gaps"])
    # No unattended study from a composite query. Revalidate every cited version at commit.
    refs = SearchSources(hits, revision, policy, query, {"gaps": [], "ambiguous": False}, None)
    refs.is_plan = True
    return "\n".join(lines), refs


def _lookup(home, name, query, *, report=False):
    from .home_gaps import enabled_revision
    from .home_research import research

    space = _SPACE_NAMES[name]
    with home.db.sessions() as s:
        revision = check_enabled(s).revision
        policy = home_spaces.policy(s, space)
        if not policy["chat_search"]:
            return f"{name}空间没有开放聊天查询。可在「空间设置」中允许检索和聊天查询。", {}
        if report:
            return _report(s, name, query, revision, policy)
        discovery = enabled_revision(s, space)
        result = research(s, query, space=space)

    hits = result["hits"]
    if result["ambiguous"]:
        reply = result["gaps"][0]
    elif result["mode"] != "rag":
        label = "动态专题" if result["mode"] == "wiki" else "多轮核对"
        lines = [f"{label} · {result['rounds']} 轮", result["answer"]]
        lines.extend(
            f"[{i}] 《{r['title']}》第 {r['version']} 版，{r['location']}"
            for i, r in enumerate(hits, 1)
        )
        lines.extend("缺少证据 · " + gap for gap in result["gaps"])
        reply = "\n".join(lines)
    else:
        hits = home.rank_sources(query, hits, revision, 5, space=space)["results"]
        if hits:
            lines = [
                f"《{r['title']}》第 {r['version']} 版，{r['location']}\n{r['quote']}" for r in hits
            ]
            reply = "我找到了以下原文。\n\n" + "\n\n".join(lines)
        else:
            reply = "当前知识库里没找到足够的原文。可以补充文件名或关键词。"
    if space != "life":
        reply = f"【{name}空间】\n" + reply
    return reply, SearchSources(hits, revision, policy, query, result, discovery)


def _current_life(s):
    prefs = check_enabled(s)
    # Feedback is only used for activity preferences, never for chat.
    life, _ = home_life._state(s, home_life._now(), {})
    return prefs, life


def expression(db):
    from . import outlook

    with db.sessions() as s:
        try:
            prefs, life = _current_life(s)
        except HTTPException:
            return {}
        direction = outlook.expression(s, prefs)
    # Never forward a receipt, article, goal or evidence row.
    state = {"style": STYLES[prefs.temperament], "location": "后端 Mac 是自己的家"}
    if direction:
        state["direction"] = direction
    if life["mood"]["evidence"]:
        state["mood_7d"] = life["mood"]["label"]
    for trait in ("persistence", "variety"):
        if life["personality"][trait]["days"]:
            state[trait + "_28d"] = True
    for goal in life["goals"]:
        if goal["status"] == "completed":
            state["goal_progress"] = "已达标"
            break
        if goal["status"] == "active" and goal["progress_days"]:
            state["goal_progress"] = "有进展"
    return state


def _mood_reply(mood, explain):
    evidence = mood["evidence"]
    if not evidence:
        return "近 7 天没有可用的居家活动记录，我还说不准最近的心情。"
    feeling = {
        "兴致高": "我这会儿兴致挺高的。",
        "想歇歇": "我这会儿有点想歇歇。",
        "平和": "我现在心情挺平和的。",
    }[mood["label"]]
    progress = sum(bool(day["verified"]) for day in evidence)
    blocked = sum(bool(day["blocked"]) for day in evidence)
    reasons = []
    if progress:
        reasons.append(f"有 {progress} 天取得了进展")
    if blocked:
        reasons.append(f"有 {blocked} 天受阻")
    reply = feeling + "近 7 天里，我的居家活动" + "，".join(reasons) + "。"
    if explain:
        reply += "越近的事情越影响我的心情。同一项活动一天里遇到相同的情况，我只记一次。"
    return reply


def _contact_reason(db, turn_id):
    """Explain only the immediately preceding message in this same chat."""
    with db.sessions() as s:
        turn = s.get(Record, turn_id)
        sid = json.loads(turn.payload).get("session_id") or "legacy"
        previous = s.scalar(initiative._latest(initiative._records(
            "turn", Record.id != turn_id,
            func.coalesce(initiative.DATA["session_id"].astext, "legacy") == sid,
        )).limit(1))
        if previous and previous.status == "completed":
            live = Service(db)._live_contact(s, previous, json.loads(previous.payload))
            if live:
                item, sources = live
                return item["reason"], {r.id: r.revision for r in [previous, *sources]}
        return "这段对话里，上一条没有我能核实的主动留言。", {}


def answer(home, text, turn_id):
    words = text.strip().rstrip("。！？?!")
    if re.fullmatch(
        r"(?:你|Fairy)?(?:会不会|可以|能不能|会|能)?(?:主动|自己)?(?:来)?"
        r"(?:向我求助|找我帮忙|找我要(?:权限|账号|密码)|向我申请授权|发求助卡片)(?:吗|呢)?"
        r"|(?:你)?(?:现在)?有(?:没有)?什么需要我帮忙的(?:吗|呢)?|看看求助(?:卡片)?", words,
    ):
        from .home_requests import inbox

        with home.db.sessions() as s:
            from .home import host_active

            live = host_active(s)
            contact = initiative._prefs(s)["enabled"]
        count = inbox(home)["pending_count"] if live else 0
        if live:
            state = f"现在有 {count} 项等你处理。" if count else "现在没有待处理的求助。"
            state += ("需要你时，我会按联系设置在聊天里发卡片。" if contact
                      else "主动联系已关闭，卡片只放在求助列表里。")
        else:
            state = "这台机器还没启用居家活动。"
        return (state + "手机通知里有「求助与授权」，你可以核对用途、选择或拒绝。"
                "密码和验证码只在官方页面填写，不要发给我。"), {}
    if re.fullmatch(r"你?(?:刚才|刚刚|这次)你?(?:为什么|怎么|为啥)(?:会)?(?:主动)?(?:来找我|联系我|给我发消息)(?:的|呢|呀)?", words):
        return _contact_reason(home.db, turn_id)
    if re.fullmatch(r"(?:你今天|今天你?)(?:有没有)?主动(?:来)?(?:找|联系)过?我(?:吗|呢)?", words):
        return initiative.today_summary(home.db), {}
    if re.fullmatch(r"你?(?:今天|最近|现在)?你?有(?:没有)?什么想(?:和我|跟我)?分享的(?:事|发现)?(?:吗|呢)?", words):
        from .home_sharing import suggest

        with home.db.sessions() as s:
            prefs = initiative._prefs(s)
            if not prefs["share_experiences"]:
                return "生活分享已关闭。你仍可以在「Fairy 的家」查看活动记录。", {}
            item = suggest(s, initiative._clock(), initiative._suppressed(s),
                           adaptive=prefs["contact_mode"] == "adaptive")
            if not item:
                if prefs["contact_mode"] == "adaptive":
                    return "这会儿还没有特别想分享的新发现，等有意思的事再聊吧。", {}
                return "过去一天里，我还没有能核实又没分享过的新发现。", {}
            return item["reply"], {rid: s.get(Record, rid).revision for rid in item["refs"]}
    if words in ("停止居家活动", "暂停居家活动", "Fairy，停止居家活动"):
        home.stop()
        return "已停止居家活动。已发出的操作不会自动撤销，重新启用需要在管理台确认。", {}
    plan = _PLAN.fullmatch(words)
    query = _QUERY.fullmatch(words)
    skill = re.fullmatch(r"使用学到的技能[ ：:]+(\S{1,160})\s+(.{1,4000})", words, re.DOTALL)
    reuse = re.fullmatch(r"用已学方法处理[ ：:]+(.{1,4000})", words, re.DOTALL)
    recent = words in ("你刚才在家做了什么", "你在家做了什么", "居家活动记录")
    motive = words in (
        "你为什么想在家玩游戏",
        "你在家是怎么选的",
        "你在家的时候在想什么",
        "为什么选这个活动",
    )
    try:
        if words in ("重新执行上次调研", "重做上次调研", "更新上次调研"):
            return _rerun(home, turn_id)
        if plan:
            return _lookup(home, plan[1] or "生活", plan[2], report=True)
        if re.match(r"^(?:请|帮我)?调研.{0,16}知识库", words):
            return "请一次指定一个知识库，例如「调研工作知识库：项目预算；交付时间」。", {}
        if words in ("你最近心情怎么样", "你现在心情怎么样", "你心情怎么样", "你为什么有这种心情"):
            with home.db.sessions() as s:
                _, life = _current_life(s)
            return _mood_reply(life["mood"], words == "你为什么有这种心情"), {}
        if (
            not reuse
            and not skill
            and not query
            and not recent
            and not motive
            and words not in COMMANDS
        ):
            local = command(home, words, turn_id)
            if local is not None:
                return local
            if re.match(
                r"^(?:请|帮我)?(?:查询|搜索|查一下|查).{0,12}知识库|^(?:使用学到的技能|用已学方法处理|学习生活资料)",
                words,
            ):
                return (
                    "请一次指定一个空间，例如“查工作知识库 关键词”。“查我的知识库”默认查生活空间。",
                    {},
                )
            return None
        if skill or reuse:
            from .home_learning import apply_in_chat

            return apply_in_chat(home, skill[1] if skill else None, skill[2] if skill else reuse[1])
        if query:
            return _lookup(home, query[1] or "生活", query[2].strip())
        if motive:
            with home.db.sessions() as s:
                check_enabled(s)
                game_only = words == "你为什么想在家玩游戏"
                match = next(
                    (
                        r
                        for r in _history(s)
                        if r["autonomous"]
                        and r["status"] == "completed"
                        and (not game_only or r["activity"] == "game")
                    ),
                    None,
                )
                if not match:
                    return "我还没有可以解释的自主活动记录。", {}
                parts = [match.get("wish"), match["reason"], match.get("lesson")]
                return "\n".join(filter(None, parts)), {}
        if recent:
            with home.db.sessions() as s:
                check_enabled(s)
                last = _history(s, 1)
                if not last:
                    return "家里还没有活动记录。", {}
                item = last[0]
                for rid in item.get("source_ids", []):
                    row = s.get(Record, rid)
                    if not row or row.status != "active":
                        return "上次阅读的资料已经撤回。", {}
                return item.get("summary", "我还在处理这次活动。"), {
                    rid: s.get(Record, rid).revision for rid in item.get("source_ids", [])
                }
        receipt = home.run(Action(activity=COMMANDS[words]), key="home-turn:" + turn_id)
        return receipt.get("summary", "正在处理。"), {rid: 1 for rid in receipt.get("source_ids", [])}
    except HTTPException as exc:
        if exc.detail == "space_tool_disabled":
            return "当前空间已停用这项工具，可以在空间设置中调整。", {}
        if exc.detail == "skill_input_mismatch":
            return "这份输入不符合已验证的样例，暂时无法套用这个方法。", {}
        if exc.detail == "home_activity_denied":
            return "这个活动还没获准，请在管理台的「Fairy 的家」里检查活动范围。", {}
        if exc.detail == "desktop_paused":
            return "你已接管 Mac。请先解除接管，再告诉我要做什么。", {}
        if exc.detail == "home_busy":
            return "我还有一项活动没结束，暂时没有开始新的操作。", {}
        return "请先在管理台的「Fairy 的家」确认这台 Mac 并开启居家活动。", {}
