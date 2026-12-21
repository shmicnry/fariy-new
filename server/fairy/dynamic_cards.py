"""Owner chat presentation. Templates store layout choices, never reply text or executable actions."""
from copy import deepcopy
from datetime import date
import hashlib
import json
import re

from sqlalchemy import select, text as sql

from . import card_layout, chat_voice, decision
from .service import fail
from .store import Record, view

_ACTIONS = ["copy", "speak", "share", "favorite", "feedback"]
_LITERAL = re.compile(r"(?:请)?(?:帮我|给我)?(?:做|做成|生成|制作|整理成)(?:一?[张个])?(?:动态)?卡片[：:]\s*(.+)", re.S)
_REQUEST = re.compile(r"(?:(?:做成|用|以|生成|整理成)(?:一?[张个])?|(?:做|给我|制作)一?[张个]).{0,12}卡片")
_PLAIN = re.compile(r"纯文本|只用文字|(?:别|不要|不用|无需|不需要|不想|请勿)[^。！？\n，,]{0,12}卡片")
_STYLE = {
    "save": ("保留这个卡片样式", "保存这个卡片样式", "这个样式不错，以后就这么发", "以后卡片就这样发"),
    "compact": ("这张卡片太长了", "以后这类卡片简洁一点", "卡片精简一点", "卡片简洁一点"),
    "expanded": ("这张卡片太短了", "卡片详细一点", "以后这类卡片详细一点"),
    "auto": ("恢复自动排版", "卡片恢复自动排版"),
    "undo": ("撤销卡片样式", "撤销上次卡片调整", "换回之前的卡片样式"),
    "optimize": ("优化这张卡片", "优化卡片排版", "优化一下这张卡片"),
}
_MESSAGES = {
    "save": "已保留样式，之后的同类卡片会优先沿用兼容的布局。",
    "compact": "已切换到精简样式，下次发送同类卡片时生效。",
    "expanded": "之后的同类卡片会展开更多细节。",
    "auto": "已恢复自动排版，之后会根据内容选择样式。",
    "undo": "已恢复上次调整前的样式，下次发送同类卡片时生效。",
    "optimize": "之后会按同类卡片的内容优化排版，优先展示重点，长说明可展开。",
}


def literal(words):
    if match := _LITERAL.fullmatch(words.strip()):
        return match[1].strip()


def command(words):
    return next((key for key, phrases in _STYLE.items() if words in phrases), None)


_RECAST = re.compile(
    r"(?:请|麻烦)?(?:帮我|给我)?(?:把|将)?(?:刚才|刚刚|上面|前面|上述|上一条|这|那)?"
    r"(?:你说|你发|你回复|这段|这个|这些|那段)?的?(?:内容|回答|回复|建议|文字|信息|方案)?"
    r"(?:整理|汇总|总结|归纳|排版)?(?:一下|下)?(?:用|以|改为|换成|做成|改成|转成|整理成|生成|成)?"
    r"(?:一?[张个])?(?:动态)?卡片(?:的?形式|的?方式|版)?(?:重新)?(?:发给我|发我|给我|展示|呈现|显示|发一下)?[吧啊呀]?"
)


def reformat(service, turn, words):
    from .continuity import adjacent

    def compact(value):
        return re.sub(r"[\s，,。！!、]+", "", value)

    phrase = compact(words)
    explicit = _RECAST.fullmatch(phrase) and phrase != "卡片"
    if not explicit and not re.fullmatch(r"[\w]{3,32}", phrase):
        return
    rows = adjacent(service, turn, 1 if explicit else 2, after_card_request=not explicit)
    if not explicit:
        if len(rows) != 2:
            return
        last = rows[0][0]
        if not _RECAST.fullmatch(compact(last["text"])) or not (
            (last.get("model_route") or {}).get("local_outcome") == "clarification"
            or last["reply"].rstrip().endswith(("？", "?"))
        ):
            return
        # Bind a short clarification only when it names the adjacent source, in order.
        topic = phrase.replace("的", "")
        source = rows[1][0]
        def identifies(value):
            # Require an exact compact title or a bounded ordered subsequence.
            subject = compact(value).replace("的", "")
            at = subject.find(topic[0])
            for char in topic[1:]:
                if at < 0:
                    return False
                at = subject.find(char, at + 1, at + 7)
            return at >= 0

        if len(topic) < 3 or not any(identifies(value) for value in (source["text"], source["reply"][:160])):
            return
    if rows:
        source, snapshot = rows[-1]
        route = source.get("model_route") or {}
        if (route.get("provider") in ("ollama", "cloud", "card_layout", "verified_tools", "searxng")
                and route.get("local_outcome") not in ("clarification", "refused")
                and route.get("reply_mode") != "voice"):
            return service.finish_turn(turn["id"], text=source["reply"], snapshot=snapshot,
                                       presentation=_comparison(source),
                                       metadata={"provider": "card_layout", "cloud_used": False, "reformatted": True,
                                                 "decision": decision.receipt("format", "verified",
                                                     ["context", "check", "format"], continued=True)})
    if explicit:
        return service.finish_turn(turn["id"], text="要整理哪段内容？可以引用原消息。",
                                   metadata={"provider": "local_facts", "cloud_used": False})


def _model_layout(reply, hint):
    # The model only partitions already verified lines. No second copy of a fact,
    # arbitrary link, action, script or presentation-specific prompt is executed.
    if not isinstance(hint, str) or len(hint) > 256 or re.search(r"https?://|javascript:|~~~|`{3}", reply, re.I):
        return
    family, _, layout = hint.partition("|")
    if not re.fullmatch("[a-z][a-z0-9_]{0,23}", family):
        return
    lines = [line.strip() for line in reply.splitlines() if line.strip()]
    if layout.startswith("list:") and (card := card_layout.numbered_list(lines, "custom_" + family, layout)):
        return card
    if len(lines) < 2:
        return
    offset = 1
    blocks = []
    for spec in layout.split(","):
        match = re.fullmatch(r"(text|heading|quote|details|list|timeline|metrics|table):([1-9][0-9]?)", spec.strip())
        if not match:
            return
        kind, count = match[1], int(match[2])
        group = lines[offset:offset + count]
        if len(group) != count:
            return
        offset += count
        if kind in ("list", "timeline"):
            blocks.append(dict(kind=kind, items=group))
        elif kind == "metrics":
            blocks.append(dict(kind=kind, rows=[re.split("[:：]", line, 1) for line in group]))
        elif kind == "table":
            rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in group]
            blocks.append(dict(kind=kind, rows=rows))
        else:
            blocks.append(dict(kind=kind, text="\n".join(group)))
    if len(blocks) == 1 and blocks[0]["kind"] == "timeline" and len(blocks[0]["items"]) == 1:
        return
    if offset == len(lines):
        return card_layout.checked("custom_" + family, lines[0], blocks)


def _template(s, family):
    row = s.scalar(select(Record).where(
        Record.scope == "card_styles_private", Record.kind == "dynamic_card_style",
        sql("payload::jsonb->>'family'=:family").bindparams(family=family)))
    return row, json.loads(row.payload) if row else dict(family=family, current={}, history=[])


def _arrange(card, pref):
    blocks = card["blocks"]
    # A saved slot is a presentation preference, never a license to drop new data.
    for block, target in zip(blocks, pref.get("slots", [])):
        pair = {block["kind"], target}
        if pair <= {"list", "timeline"} or pair <= {"text", "details"}:
            block["kind"] = target
    weight = sum(max(3 if b["kind"] == "article" else 1, len(b.get("items", [])), len(b.get("rows", [])),
                     (len(b.get("text", "")) + 79) // 80) for b in blocks)
    optimized = pref.get("optimize")
    style = pref.get("style") or ("compact" if weight >= (7 if optimized else 12) else "standard")
    if optimized and weight < 7:
        style = "expanded"
    for index, block in enumerate(blocks):
        if style == "expanded" and block["kind"] == "details":
            block["kind"] = "text"
        if (style == "compact" and index and block["kind"] == "text"
                and len(block["text"]) > (80 if optimized else 160)):
            block["kind"] = "details"
        if optimized and block["kind"] == "list" and all(
                re.match(r"^(?:\d{1,2}[:：点]|星期|周[一二三四五六日天])", item) for item in block["items"]):
            block["kind"] = "timeline"
    return style


def _comparison(data):
    route = data.get("model_route") or {}
    saved = data.get("dynamic_card") or {}
    if route.get("provider") in ("ollama", "cloud"):
        return legacy_comparison(data["reply"], data.get("finished_at"))
    if saved.get("family") == "comparison" and "feedback" not in saved.get("actions", []):
        return deepcopy(saved)
    if saved.get("family") == "catalog" and saved.get("destinations") and route.get("provider") in ("searxng","card_layout"):
        return deepcopy(saved)
    if saved.get("family") in ("offers", "comparison", "catalog") and route.get("provider") in ("searxng", "card_layout"):
        return card_layout.checked(saved["family"], saved["title"], deepcopy(saved["blocks"]))
    if (route.get("provider") == "searxng" and route.get("price_query")
            and (route.get("decision") or {}).get("state") == "verified"):
        return offer_layout(data["reply"])


def offer_layout(reply):
    """Compatibility for verified quotes that predate structured cards."""
    body, sep, sources = reply.partition("\n\n来源：")
    scope, _, quotes = body.partition("，")
    if not sep or not quotes or len(body) > 2500:
        return
    stamp, _, terms = scope.partition(" ")
    try:
        day = date.fromisoformat(stamp)
    except ValueError:
        return
    quotes = quotes.removesuffix("这是查询时页面标注的价格，结算价可能变化。").removesuffix("结算价可能变化。")
    if not quotes.endswith("。"):
        return
    groups = []
    for group in quotes[:-1].split("；"):
        site, _, values = group.partition(" 显示 ")
        if group.startswith("页面显示"):
            site, _, _ = sources[1:].partition("](")
            values = group.removeprefix("页面显示")
        if not re.fullmatch(r"[a-zA-Z0-9.-]{1,200}", site) or f"[{site}](https://{site}/" not in sources:
            return
        groups.append((site, values))
    return offer_card(terms, day, groups, "部分搜索引擎暂未响应" in sources)


_GROUP = re.compile(r"(?:(?:[A-Za-z][A-Za-z0-9-]{1,15})\s+)?(?:[01]\d|2[0-3]):[0-5]\d(?:–(?:[01]\d|2[0-3]):[0-5]\d)?")
_LABELS = re.compile(r"(?:^|[；;、]\s*)(" + _GROUP.pattern + r")\s+")


def option_groups(value):
    from .page_evidence import variants

    marks = list(_LABELS.finditer(value))
    if not marks or marks[0].start() or len(marks) > 12:
        return []
    result = []
    for i, mark in enumerate(marks):
        end = marks[i+1].start() if i+1 < len(marks) else len(value)
        rows = variants(value[mark.end():end])
        if not rows:
            return []
        result.append((mark[1], rows))
    return result


def legacy_comparison(reply, timestamp):
    """Old prose can be reorganised, but it cannot acquire provenance or controls."""
    import unicodedata
    from datetime import datetime
    from .chat_reminders import local_zone

    if not reply or len(reply) > 3000 or "://" in reply or not reply[0].isdigit():
        return
    value = unicodedata.normalize("NFKC", reply)
    head = re.fullmatch(r"(\d{4}-\d\d-\d\d)\s+([^,。]{1,80}),\s*[a-z0-9.-]+ 显示\s+([^。]+)。"
                        r"(?:这是查询时页面标注的价格,)?结算价可能变化。", value)
    if not head or not (groups := option_groups(head[3])):
        return
    try:
        day = date.fromisoformat(head[1])
        sent = datetime.fromisoformat(timestamp).astimezone(local_zone(None)) if timestamp else None
    except ValueError:
        return
    context = f"{day} · 历史回复，价格未核实"
    if sent and day == sent.date() and all(re.search(r"\d\d:\d\d", k)[0] <= sent.strftime("%H:%M") for k, _ in groups):
        context += "，当时已过开始时间"
    card = card_layout.comparison(head[2], groups, context=context)
    if card:
        return dict(card, version=1, revision=0, style="standard", actions=["copy", "favorite", "share", "speak"])


def offer_card(terms, day, groups, partial=False):
    title = " · ".join(terms.split())
    when = f"{day.year}年{day.month}月{day.day}日  周{'一二三四五六日'[day.weekday()]}"
    if re.search(r"票|场次|班次|出发|入场", terms):
        when += " · 仅列核实到的报价，非实时余票"
    if len(groups) == 1:
        site, values = groups[0]
        if items := option_groups(values):
            notes = [f"{site} · 以结算价为准"]
            if partial:
                notes.append("部分搜索引擎暂未响应。")
            return card_layout.comparison(title, items, context=when, notes=notes)
    blocks = []
    for site, values in groups:
        rows = [["选项", "价格"]]
        for option in values.split("、"):
            match = re.fullmatch(r"(?:([A-Z]{1,4}\d{2,5}) )?(?:(\d\d:\d\d(?:–\d\d:\d\d)?) )?"
                                 r"([¥￥]?\s*\d{1,7}(?:\.\d{1,2})?\s*(?:元起?|人民币)?)", option)
            if not match:
                return
            code, times, money = match.groups()
            rows.append(["\n".join(filter(None, (code, times))) or site, money])
        blocks.extend([dict(kind="table", title=when, rows=rows),
                       dict(kind="text", text=f"{site} · 以结算价为准")])
    if partial:
        blocks.append(dict(kind="text", text="部分搜索引擎暂未响应。"))
    return card_layout.checked("offers", title, blocks)


def attach(s, data, hint=None):
    route = data.get("model_route") or {}
    provider = route.get("provider")
    if provider not in ("searxng", "home", "initiative", "open-meteo", "weatherkit", "ollama", "cloud", "card_layout"):
        return
    words, reply = data["text"], data.get("reply")
    if (not reply or data.get("media_type", "text") != "text" or data.get("media_ref")
            or data.get("reminder") or data.get("card_response") or data.get("memory_proposal_ids")
            or route.get("attachment_source_turn_id") or route.get("answer_basis")
            or route.get("reply_mode") == "voice" or route.get("contact_status")):
        return
    if provider == "ollama" and route.get("local_outcome") != "answered":
        return
    if chat_voice.voice_answer_question(words) or (provider != "card_layout" and _PLAIN.search(words)):
        return
    force = provider == "card_layout" or bool(_REQUEST.search(words))
    comparison = hint if (provider == "card_layout" and route.get("reformatted") or
                          provider == "searxng" and route.get("price_query")
                          and (route.get("decision") or {}).get("state") == "verified") else None
    if provider == "searxng" and route.get("catalog_query") and hint and hint.get("family") == "catalog":
        comparison = hint
    sections = card_layout.sections(reply) if provider in ("ollama", "cloud", "card_layout") else None
    if provider == "ollama" and isinstance(hint, card_layout.Grouping):
        sections = card_layout.bind_groups(reply, hint) or sections
    if comparison and "actions" in comparison:
        data["dynamic_card"] = projected_style(s, comparison)
        return
    if comparison or sections:
        card = comparison or sections
    elif provider == "searxng":
        return
    elif provider in ("ollama", "cloud") and (past := legacy_comparison(reply, data.get("finished_at"))):
        data["dynamic_card"] = projected_style(s, past)
        return
    elif hint is not None and provider == "ollama":
        card = _model_layout(reply, hint)
        if not card and force:
            card = card_layout.build(words, reply, route, force=True)
    else:
        card = card_layout.build(words, reply, route, force=force)
    if route.get("reformatted") and "\n\n来源：" in reply:
        body, _, links = reply.rpartition("\n\n来源：")
        if "](https://" in links or "](http://" in links:
            # Links remain attached to the unmodified transcript. They cannot create card actions.
            reply = body + "\n\n来源链接见原文。" + ("部分搜索引擎暂未响应。" if "部分搜索引擎暂未响应" in links else "")
    if route.get("reformatted") and not re.search(r"https?://|javascript:|~~~|\x60{3}", reply, re.I):
        if not card or (len(card["blocks"]) == 1 and (
                card["blocks"][0]["kind"] == "text" or ("\n" not in reply and re.search("[。！？]", reply)))):
            # Keep the original for copy/share. Separate labelled sections in one-line prose.
            parts = re.split(r"(?<=[。！？])\s*(?=[^。！？：:\n]{1,14}[：:])|\n+", reply.strip())
            parts = [p.strip() for p in parts if p.strip()]
            title = "Fairy"
            if len(parts) > 1 and len(parts[0]) <= 80 and not re.search("[:：]", parts[0]):
                title = parts.pop(0)
            blocks = [dict(kind="text", text=p[i:i+1800]) for p in parts for i in range(0, len(p), 1800)]
            card = card_layout.checked("general", title, blocks) or card
    if not card:
        return
    if provider == "card_layout" and not (comparison or sections):
        # Two pasted lists with unrelated titles must not inherit each other's preferences.
        key = card["title"] if card["title"] != "Fairy" else card["blocks"][0]["kind"]
        card["family"] = "literal_" + hashlib.sha256(key.encode()).hexdigest()[:16]
    data["dynamic_card"] = projected_style(s, card)


def projected_style(s, card):
    """A projection can use style preferences without changing the historical turn."""
    row, settings = _template(s, card["family"])
    return dict(card, version=1, revision=row.revision if row else 0,
                style=_arrange(card, settings["current"]), actions=_ACTIONS)


def _feedback_card(s, data):
    saved = data.get("dynamic_card")
    route = data.get("model_route") or {}
    if data.get("hidden_roles") or data.get("media_ref") or data.get("media_type", "text") != "text":
        return saved
    if (not saved and data.get("owner_chat") and route.get("provider") == "searxng"
            and route.get("price_query") and (route.get("decision") or {}).get("state") == "verified"
            and not _PLAIN.search(data.get("text", ""))):
        if offer := offer_layout(data.get("reply", "")):
            return projected_style(s, offer)
    if (saved and saved.get("family") in ("general", "comparison")
            and route.get("provider") in ("ollama", "cloud")
            and (saved.get("family") == "comparison" or saved.get("blocks")
                 and saved["blocks"][0].get("kind") in ("list","timeline"))):
        if past := legacy_comparison(data.get("reply"), data.get("created_at")):
            return projected_style(s, past)
    if saved and saved.get("family") in ("offers","comparison","catalog") and "feedback" not in saved.get("actions", []):
        return projected_style(s, saved)
    return saved


def _change(db, s, card, action, revision=None):
    row, settings = _template(s, card["family"])
    version = row.revision if row else 0
    if revision is not None and revision != version:
        fail(409, "dynamic_card_style_changed")
    history = settings["history"]
    if action == "undo":
        if not history:
            return dict(message="没有可撤销的样式调整。", revision=version)
        settings["current"] = history.pop()
    else:
        if action == "save":
            pref = dict(style=card["style"], slots=[b["kind"] for b in card["blocks"]])
        elif action in ("compact", "expanded"):
            pref = dict(style=action, slots=settings["current"].get("slots", []))
        elif action == "optimize":
            pref = dict(optimize=True)
        else:
            pref = {}
        if pref == settings["current"]:
            return dict(message="已在使用这个样式。", revision=version)
        settings["history"] = [*history[-9:], settings["current"]]
        settings["current"] = pref
    if row:
        row.payload = json.dumps(settings)
        row.revision += 1
    else:
        db.add(s, "card_styles_private", "dynamic_card_style", settings)
    return dict(message=_MESSAGES[action], revision=version + 1)


def feedback(service, turn_id, action, revision, key):
    body = dict(kind="dynamic_card_feedback", turn_id=turn_id, action=action, revision=revision)
    with service.db.tx() as s:
        turn = service.get(s, turn_id, "turn")
        data = view(turn)
        service.active_topic(s, data.get("session_id") or "legacy")
        card = _feedback_card(s, data)
        if turn.status != "completed" or not card or "feedback" not in card["actions"]:
            fail(404, "dynamic_card_unavailable")
        if cached := service.replay(s, key, body):
            return cached
        result = _change(service.db, s, card, action, revision)
        service.remember_result(s, key, body, result)
        return result


def adjust_recent(db, s, data, action):
    # Don't guess across conversations or reach past an unrelated reply.
    last = s.scalar(select(Record).where(
        Record.scope == "owner", Record.kind == "turn", Record.status == "completed",
        sql("payload::jsonb->>'call_only' IS DISTINCT FROM 'true'"),
        sql("coalesce(payload::jsonb->>'session_id','legacy')=:sid").bindparams(sid=data.get("session_id") or "legacy"),
        sql("payload::jsonb#>>'{model_route,provider}' IS DISTINCT FROM 'card_style'"),
    ).order_by(Record.created_at.desc(), Record.id.desc()).limit(1))
    card = last and _feedback_card(s, view(last))
    if not card:
        return "这个话题的上一条回复没有可调整的卡片。"
    return _change(db, s, card, action)["message"]
