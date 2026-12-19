"""Read-only views of owner commitments, capability prerequisites and verified observations.

Device data, model prose, and the ability to execute an action are intentionally separate.
Keep the evidence used for a follow-up in the same topic and revalidate it on commit.
"""
from datetime import datetime, timezone
import json
import re

from sqlalchemy import select, text, tuple_

from . import expression as feedback_text
from . import action_check, capability_center, chat_capabilities, growth, initiative
from .device_location import STATUS, asks_city_only, asks_local_weather, asks_location_status, status_answer
from .store import Record

_STATES = {"waiting_permission": "待授权", "waiting_input": "待补充", "waiting_confirmation": "待确认",
           "completed": "已完成", "cancelled": "已取消", "blocked": "受阻", "review": "待复核"}
_FIXES = {"precise": "单次定位成功", "approximate": "取得大致位置", "city": "取得所在城市"}
_OBSERVATIONS = {**_FIXES, "denied": "定位未获允许", "restricted": "定位受系统限制",
                 "stale": "位置已过期", "unavailable": "定位状态暂不可用",
                 "authorized": "手机允许使用定位", "undetermined": "定位尚未授权"}
_REVIEW = re.compile(
    r"(?:那|你|请|再|自己|好好|仔细|重新|难道|不是|刚才|刚刚|确定|真的|已经|不|就|明明|能|还|有点|很|挺|非常|觉得|这|说的|前后|不是很)*"
    r"(?:矛盾|不一致|确认一下|核实一下|检查一下|想想|确定|做到了|成功了|做过|办到了|可以做到|搞错了|自相矛盾)(?:了|吧|吗|么|呢|呀|啊|过)*"
)
_HISTORY = re.compile(r"(?:你|我|帮我|请|查看|看看|检查|核对|一下|现在|刚才|还有|哪些|什么|有什么|的|未完成|没完成|没办完|待办|答应我|给我|正在进行|正在处理|还没办完|还没完成)*(?:承诺|任务进度|任务|事情没办完|事没办完|正在做什么)(?:有哪些|吗|呢|了)?")
_CAPABILITY = re.compile(r"(?:你|请问你)(?:现在|目前|到底)?(?:能不能|不能|能否|能|可以|会不会|会|有没有|支持|是不是|可不可以|有).{0,18}(?:天气|气温|天气预报|温度)(?:功能|的能力|吗|呢|么)*")


def _approval_open(s, reminder):
    key = reminder.get("approval_id")
    row = s.get(Record, key) if key else None
    if not row or row.kind != "approval" or row.scope != "owner" or row.status != "active":
        return False
    data = json.loads(row.payload)
    expires = initiative._instant(data.get("expires_at"))
    return data.get("decision") is None and expires is not None and expires > datetime.now(timezone.utc)


def _events(s, service, *, turn=None, limit=40, work_only=False):
    stmt = select(Record).where(Record.scope == "owner", Record.kind == "turn", Record.status == "completed",
                                initiative.DATA["owner_chat"].as_boolean().is_(True))
    if work_only:
        stmt = stmt.where(text("(payload::jsonb->'reminder' IS NOT NULL OR "
                               "payload::jsonb#>>'{model_route,desktop_task}' IS NOT NULL)"))
    if turn:
        stmt = stmt.where(tuple_(Record.created_at, Record.id) < (turn["created_at"], turn["id"]),
                          text("coalesce(payload::jsonb->>'session_id','legacy') = :topic")
                          .bindparams(topic=turn.get("session_id") or "legacy"))
    suppressed = initiative._suppressed(s)
    for row in s.scalars(stmt.order_by(Record.created_at.desc(), Record.id.desc()).limit(limit)):
        data = json.loads(row.payload)
        refs = data.get("source_ids", [])
        if (data.get("call_only") or row.id in suppressed or suppressed.intersection(refs)
                or not service.turn_source_visible(s, row)):
            continue
        sources = [s.get(Record, ref) for ref in refs]
        if any(not src or not service.source_eligible(src) or not service.turn_source_visible(s, src)
               for src in sources):
            continue
        reminder = data.get("reminder") or {}
        if reminder.get("state") == "proposed" and not _approval_open(s, reminder):
            data["reminder"] = {"state": "resolved"}
        yield row, data, data.get("model_route") or {}


def _age(row, at):
    return (at - datetime.fromisoformat(row.created_at)).total_seconds()


def _task(route, reminder):
    """Return only closed vocabulary summaries. Never copy a reminder body, card or location."""
    if reminder and reminder.get("state") == "resolved":
        return
    if gap := route.get("gap"):
        fact = feedback_text.Gap(**gap)
        return dict(goal=fact.subject, state="waiting_input", next_step=fact.step())
    if task := route.get("v18_task"):
        return task
    if route.get("daily_brief"):
        return dict(goal="每日新闻简报", state="completed", next_step="已核对订阅，实际投递受新闻和主动联系设置影响")
    if route.get("brief_draft"):
        return dict(goal="每日新闻简报", state="waiting_confirmation", next_step="回到原话题核对主题和时间")
    if reminder:
        state = reminder.get("state")
        outcome = {"created": "completed", "pending": "waiting_confirmation", "proposed": "waiting_confirmation",
                   "cancelled": "cancelled"}.get(state, "review")
        goal = {"note": "保存便笺", "todo": "安排待办", "approval": "事项确认"}.get(reminder.get("subtype"), "设置提醒")
        return dict(goal=goal, state=outcome, next_step={"created": "已核对建卡回执", "cancelled": "本次已取消"}
                    .get(state, "在原话题核对卡片"))
    outcome = route.get("location_result")
    if outcome in _OBSERVATIONS:
        success = outcome in _FIXES
        failed = route.get("forecast_missing")
        goal = ("查询当地天气" if outcome == "city" else "获取手机位置") if success else "核实手机定位"
        if route.get("city_only"):
            goal = "获取当前城市"
        state = ("blocked" if failed else "completed") if success or outcome == "authorized" else (
            "waiting_permission" if outcome in ("denied", "undetermined") else "blocked")
        advice = {"denied": "定位未获允许，如仍需要请核对手机设置或提供城市",
                  "undetermined": "需要位置时，请在 iPhone 发起一次定位",
                  "restricted": "定位受限，查天气时可直接提供城市",
                  "stale": "位置过期，请在手机上重新定位",
                  "unavailable": "手机暂不可用，请在 iPhone 前台重试"}
        return dict(goal=goal, state=state, next_step="暂时没有预报，稍后可重查" if failed else
                    advice.get(outcome, _OBSERVATIONS[outcome]))
    if route.get("action_check"):
        return dict(goal="核实任务结果", state="review", next_step="已拦截未经验证的回答，需核对原任务")


def task_summary(route, reminder):
    task = _task(route or {}, reminder)
    if task:
        return dict(goal=task["goal"], state=_STATES[task["state"]], next_step=task["next_step"])


def capability_list(phrase):
    """Recognize only complete, read-only lists. Never dispatch a subset."""
    if len(phrase) > 125 or not (question := re.fullmatch(
            r"(?:请问)?你(?:现在|目前)?(?:能不能|能否|可以|支持|会|能|可不可以)(?:同时)?(.+?)(?:吗|呢|么)", phrase)):
        return
    parts = re.split(r"以及|和|与|、|，|,", question[1])
    if not 2 <= len(parts) <= 4:
        return
    features = []
    for part in parts:
        if re.fullmatch(r"(?:查询?|看)?(?:城市)?(?:天气|气温)", part):
            feature = "weather"
        elif part in ("定位", "手机定位", "获取手机位置"):
            feature = "location"
        else:
            feature = chat_capabilities.feature_inquiry(f"你能{part}吗")
        if feature not in capability_center._LABELS or feature in features:
            return
        features.append(feature)
    return features


def _checked_list(actions, features):
    states = {item["key"]: item for item in capability_center.directory(actions)}
    rows = ["我逐项核对了当前状态，本次未执行操作。"]
    for key in features:
        item = states[key]
        rows.append(f"· {item['label']}（{item['state']}）" + item["detail"].split("。")[0] + "。")
    return "\n".join(rows)


def is_challenge(words):
    return len(words) <= 45 and _REVIEW.fullmatch(re.sub(r"\s+", "", words).strip("。！？?!，,."))


def followup(service, turn, words, location, actions):
    """Answer a challenge without replaying any writes or requesting another fix."""
    phrase = re.sub(r"\s+", "", words).strip("。！？?!，,.")
    status = location.status if location and location.status in STATUS else None
    inquiry = asks_location_status(phrase) or status in ("authorized", "undetermined")
    challenge = is_challenge(phrase)
    pending = 5 <= len(phrase) <= 45 and _HISTORY.fullmatch(phrase)
    weather = (_CAPABILITY.fullmatch(phrase) and not re.search("每天|简报|给我|帮我|提醒|别人|如果|假设|翻译", phrase))
    # Generic weather questions can use the normal chat/search route, including
    # a previously supplied city. A local reference requires a fresh phone reply.
    city_only = asks_city_only(phrase)
    local = re.search(r"我(?:所在|所在地|现在的位置|这)|这里|这儿|当地|本地|当前位置|当前城市|附近", phrase)
    if not location and (city_only or local and asks_local_weather(phrase)):
        route = {"provider": "iphone_location", "cloud_used": False}
        if city_only:
            reply = feedback_text.Gap("missing", "手机所在城市", via="iPhone 的位置分享")
        else:
            route.update(weather_day=next((d for d in ("明天", "后天") if d in words), "今天"), forecast_days=1)
            reply = feedback_text.CITY
        return service.finish_turn(turn["id"], text=reply, metadata=route)
    if (re.fullmatch(r"(?:请问)?你(?:能否|能不能|可以|支持|会|能|可不可以).{0,55}(?:吗|呢|么)", phrase)
            and re.search("简报|早报|新闻", phrase) and re.search("定位|气温|天气|温度", phrase)
            and not re.search("翻译|转述|取消|停止|不要|别人|第三方", phrase)):
        answer = actions()
        reply = ("可以把国内外新闻和气温放在同一份简报。用手机按次获取城市，保存城市需单独确认。"
                 "每天按你确认的城市查询，不会后台定位。" + answer["briefings"])
        return service.finish_turn(turn["id"], text=reply, metadata={
            "provider": "capabilities", "cloud_used": False, "review_level": "plan", "review_feature": "briefings"})
    if not location and (features := capability_list(phrase)):
        return service.finish_turn(turn["id"], text=_checked_list(actions(), features), metadata={
            "provider": "capabilities", "cloud_used": False, "review_level": "verify", "review_features": features})
    if not (inquiry or challenge or weather or pending):
        return
    if location and not status and not inquiry:
        return
    refs = {}
    meta = {"provider": "capabilities", "cloud_used": False,
            "review_level": "recheck" if challenge else "verify"}
    previous = None
    prior_feature = None
    prior_features = None
    tasks = []
    review_target = None
    with service.db.sessions() as s:
        for index, (row, data, route) in enumerate(_events(s, service, turn=turn, limit=12)):
            age = _age(row, datetime.fromisoformat(turn["created_at"]))
            if age < 0 or age > 900:
                break
            if challenge or pending:
                if index == 0:
                    review_target = row.id if route.get("weather_draft") else route.get("review_task_id")
                if review_target and route.get("review_task_id") == review_target:
                    continue
                if row.id == review_target and route.get("weather_draft"):
                    meta["review_task_id"] = row.id
                    refs[row.id] = row.revision
                    if challenge:
                        tasks.append(task_summary(route, data.get("reminder")))
                        break
            task = task_summary(route, data.get("reminder"))
            if pending and task:
                if task["goal"] not in {t["goal"] for t in tasks}:
                    tasks.append(task)
                    refs[row.id] = row.revision
                continue
            if pending:
                continue
            if age > 180 and (inquiry or route.get("location_result")):
                break
            if route.get("location_result") == "authorized":
                prior_feature = "location"
                refs[row.id] = row.revision
                continue
            if route.get("location_result") in _OBSERVATIONS:
                if prior_feature == "location" and route["location_result"] not in _FIXES:
                    break  # A newer grant supersedes earlier failures, without proving a fix.
                previous = route["location_result"]
                refs[row.id] = row.revision
                break
            if challenge:
                if route.get("provider") == "capabilities" and route.get("review_features"):
                    prior_features = route["review_features"]
                    refs[row.id] = row.revision
                    break
                prior_feature = route.get("review_feature") or action_check.domain(data["text"])
                if task or prior_feature:
                    if task:
                        tasks.append(task)
                    refs[row.id] = row.revision
                break
            if route.get("provider") != "capabilities" and not route.get("weather_draft"):
                break
    if pending:
        reply = ("这个话题最近的任务回执如下。\n" + "\n".join(
            f"· {t['goal']}（{t['state']}） {t['next_step']}" for t in tasks[:5])
                 if tasks else "这个话题最近 15 分钟没有可核实的任务回执。可发「查看每日简报」或查看提醒卡片。")
    elif inquiry or (challenge and previous):
        reply = status_answer(status, previous)
        from . import continuity
        with service.db.sessions() as s:
            reply += continuity.location_next(s, turn, refs)
        if status:
            meta["location_result"] = status
        meta["review_feature"] = "location"
        if re.search("后台|一直|每天|持续", phrase):
            reply += "目前没有持续后台定位。"
    elif weather:
        reply = actions()["weather"]
        meta["review_feature"] = "weather"
    elif tasks:
        t = tasks[0]
        reply = f"我重新核对了「{t['goal']}」的回执，状态为{t['state']}。{t['next_step']}。"
    elif prior_features:
        reply = _checked_list(actions(), prior_features)
        meta["review_features"] = prior_features
    elif prior_feature == "location":
        reply = status_answer(status)
        meta["review_feature"] = "location"
    elif prior_feature:
        reply = capability_center.answer(actions(), prior_feature)
        meta["review_feature"] = prior_feature
    else:
        return
    return service.finish_turn(turn["id"], text=reply, metadata=meta, snapshot=refs)


TENTATIVE = "涉及预测或推测的部分，以实证为准"


def _judgment(snapshot, learn):
    """Summarise public decision facts only. No prompt, transcript or inferred rationale."""
    last = snapshot.get("last_decision") or {}
    decision = last.get("cognition")
    if not isinstance(decision, dict):
        return
    work, actor, memory = (decision.get(k) for k in ("workspace", "self", "consolidated"))
    if not all(isinstance(v, dict) for v in (work, actor, memory)):
        return
    allowed = {item["id"] for item in snapshot["seeds"]} if learn else set()
    seeds = [sid for sid in memory.get("seed_ids", []) if sid in allowed]
    basis = ["已核对本机读数" if actor.get("read_attempts") else memory.get("mode", "本轮输入")]
    if seeds:
        basis.append("参考了不同来源分别确认的经历")
    if work.get("checkpoint"):
        basis.append("已核对上一项任务回执")
    if actor.get("comparison") == "matched":
        basis.append("两种方法的本次读数一致")
    elif actor.get("read_attempts", 0) > 1:
        basis.append("已切换同类方法复查")
    if work.get("threshold", .55) > .55:
        basis.append("资源紧张，提高了背景材料的筛选门槛")
    task = work.get("task", {})
    approach = {"recheck": "重新核对", "plan": "分步处理", "research": "调研",
                "verify": "核对能力"}.get(actor.get("review"), actor.get("stance", "直接回应"))
    uncertainty = ""
    next_step = task.get("next_step", "")
    world = set(work.get("world", []))
    if world:
        basis.append("查阅了相关世界知识")
    if actor.get("comparison") == "disputed":
        uncertainty = "读数不一致"
        next_step = "核对采样时间和测量对象"
    elif "ambiguous" in world:
        uncertainty, next_step = "同名对象尚未区分", "确认具体对象"
    elif actor.get("world_review") or "disputed" in world:
        uncertainty = "依据有变化或存在分歧，结论待复核"
        next_step = "重新核对当前对象、时间和来源"
    elif world.intersection(("prediction", "hypothesis")):
        uncertainty = TENTATIVE
    elif task.get("state") in ("受阻", "待复核", "待授权", "待确认", "待补充"):
        uncertainty = task["state"]
    return dict(focus=last["focus"], approach=approach, basis=basis, uncertainty=uncertainty,
                next_step=next_step, seed_ids=seeds)


def project(service, snapshot, capabilities):
    """Owner-only. Derive a display from current settings and visible validated sources."""
    from . import continuity, method_memory, embodiment
    tasks, environment, seen, decisions = [], [], set(), []
    review = None
    current = datetime.now(timezone.utc)
    evidence = {}
    with service.db.sessions() as s:
        host = embodiment.authority(s)
        epoch = json.loads(host.payload)["epoch"] if embodiment.matches(host) and not service.db.standby else None
        learn = growth.settings(s)[0] != "off"
        prefs = initiative._prefs(s)
        owner = ["按原意继续已授权的步骤，缺少权限或改变目标时先询问。",
                 "主动联系已开启。" if prefs["enabled"] else "主动联系已关闭。"]
        directory = capability_center.directory(capabilities)
        checks = {item["key"]: item for item in directory}
        for row, data, route in _events(s, service):
            sid = data.get("session_id") or "legacy"
            age = _age(row, current)
            if not 0 <= age <= 86400:
                continue
            if (len(decisions) < 5 and epoch is not None and route.get('decision_epoch') == epoch
                    and not initiative._private(data)
                    and not data.get("media_ref") and route.get("decision")):
                from .cognition_snapshot import DecisionInfo
                try:
                    validated = DecisionInfo.model_validate(route["decision"], strict=True)
                    if 0 < len(validated.steps) <= 8:
                        decisions.append(validated.model_dump())
                except ValueError:
                    pass
            if route.get("action_check") and not review and not initiative._private(data):
                feature = checks.get(route.get("action_feature"))
                review = dict(kind="review", title=feature["label"] if feature else "答复核对",
                              state="已拦截", detail="最近一次答复缺少依据，已纠正。",
                              next_step=("当前状态 · " + feature["state"]) if feature else "以实际回执为准")
            result = route.get("location_result")
            if result in _OBSERVATIONS and not environment and age < 180:
                environment.append("最近一次手机回执 · " + _OBSERVATIONS[result] + "，仅代表当时状态。")
            if learn and not data.get("retry_of") and not initiative._private(data):
                method = _method(route, data.get("reminder"))
                if method and data.get("evidence_id"):
                    evidence.setdefault(method, set()).add(data["evidence_id"])
            task = task_summary(route, data.get("reminder"))
            if not task or (sid, task["goal"]) in seen:
                continue
            seen.add((sid, task["goal"]))
            if task["state"].startswith("待") and age > 900:
                continue
            if len(tasks) < 8:
                tasks.append(dict(task, updated_at=row.created_at))
        overview = continuity.overview(s, service, review)
        methods = [] if service.db.standby else method_memory.project(s, service.read_tools)
    active = sum(g["status"] == "active" for g in snapshot["goals"])
    reviewed = sum(m.get("subject") == "owner" for m in snapshot["memories"])
    owner.append(f"识海中有 {active} 项进行中的目标和 {reviewed} 条已确认的主人记忆。")
    environment.extend(capabilities.status[key].detail for key in ("reminders", "initiative", "desktop"))
    verified = growth.verified_lessons(service.db)
    observed = [f"近一天可核对 {len(ids)} 次 · {method}" for method, ids in evidence.items() if len(ids) >= 2]
    return dict(judgment=_judgment(snapshot, learn), decisions=decisions, methods=methods, overview=overview, owner=owner, capabilities=directory, environment=environment,
                tasks=tasks, experiences=[*verified, *observed])


def _method(route, reminder):
    # Read-only patterns from independent receipts. Revoking a source, changing the
    # installed rules or going past the observation window recomputes this projection.
    if route.get("location_result") in ("precise", "approximate") and route.get("provider") == "iphone_location":
        return "手机按需定位成功，后续仍需按当次用途核实权限。"
    if route.get("location_result") == "city" and route.get("provider") in ("open-meteo", "weatherkit"):
        return "查询本地天气只需要城市。"
    if route.get("daily_brief") and route.get("brief_schedule", {}).get("weather"):
        return "确认保存城市后，可以组合新闻和气温。"
    if reminder and reminder.get("state") == "created" and reminder.get("card_id"):
        return "建立提醒或待办后，核对卡片回执。"


_RETHINK = re.compile(
    r"(?:再|重新|深入|仔细|好好|深度)(?:深入|认真|仔细)?(?:想想|想一下|想一想|核实|检查|分析|思考|排查|评估|研究)"
    r"|(?:前后|自相|很|有点)矛盾|(?:还有|有没有|换)(?:什么|哪些|别的|其他|个)(?:办法|方法|方式|途径)"
    r"|你(?:之前|刚才|上次|以前)(?:明明|不是)|你确定吗|你怎么(?:就|又)?(?:不能|不会)|你不是有这个功能吗"
)
_COMPLEX = re.compile("一起|先.+再|同时|结合|组合|之后|然后|以及|并且")
_RESEARCH = re.compile(r"(?:帮我|请你|请|你去|你来)?(?:深入|仔细|详细)?(?:调研|研究|查阅|查资料|分析一下)")
_EXAMPLE = re.compile(r"翻译|举例|改写|润色|假如|转述|扮演|故事|写一篇|[「“]")


def prepare_review(service, turn, words, context, snapshot, capabilities, decision, *, live=False):
    """Promote complex or disputed work to the configured local reasoning route.

    Only a bounded projection of the last related task competes for attention.
    No raw receipts, locations or autonomous permission grants are sent to a model.
    """
    if len(words) > 1200 or _EXAMPLE.search(words) or context.get("source_check") or context.get("query_subject"):
        return
    domains = action_check.domains(words)
    if _RETHINK.search(words):
        mode = "recheck"
    elif len(domains) > 1 and _COMPLEX.search(words):
        mode = "plan"
    elif _RESEARCH.match(words):
        mode = "research"
    elif domains and re.search(r"你会|你能|可不可以|有没有|是否|能力|功能|权限", words):
        mode = "verify"
    else:
        return
    info = {"level": mode, "owner": "按原意继续获准步骤，改变目标或需要权限时先问。"}
    if live and mode not in ("recheck", "verify"):
        return
    if mode == "recheck" and not live:
        with service.db.sessions() as s:
            for row, data, route in _events(s, service, turn=turn, limit=5):
                elapsed = _age(row, datetime.fromisoformat(turn["created_at"]))
                if elapsed < 0 or elapsed > 900:
                    break
                task = task_summary(route, data.get("reminder"))
                prior = route.get("review_feature") or action_check.domain(data["text"])
                if route.get("location_result") and not route.get("v18_task"):
                    prior = "location"
                    if elapsed > 180:
                        break
                if domains and prior and prior not in domains:
                    break
                if task:
                    info["last_receipt"] = task
                    if decision:
                        decision["workspace"]["checkpoint"] = task
                    snapshot[row.id] = row.revision
                if prior and not domains:
                    domains = [prior]
                if task or route.get("provider") != "capabilities":
                    break
    # This field is only available to the local model and is independent of
    # optional recalled memories and card generation.
    info["capabilities"] = [
        {"key": item["key"], "name": item["label"], "state": item["state"], "related": item["related"]}
        for item in capability_center.directory(capabilities) if item["key"] in domains
    ][:4]
    context["task_review"] = info
    if decision:
        decision["self"]["review"] = mode
    return mode
