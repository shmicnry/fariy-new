"""Local evidence before generation. Only assertions made by the owner can set identity."""

import asyncio
import json
import re
from datetime import datetime, timedelta

from sqlalchemy import select, tuple_
from sqlalchemy import text as sql

from . import initiative, world
from .chat_reminders import local_zone
from .model_settings import resolve_route
from .store import Record

DAYS = {
    "前天": -2,
    "昨天": -1,
    "今天": 0,
    "今日": 0,
    "明天": 1,
    "明日": 1,
    "后天": 2,
    "大后天": 3,
}
DATE = re.compile(
    r"(?:请问|告诉我|帮我看看|现在)?("
    + "|".join(DAYS)
    + r")?(?:的日期|日期)?(?:是|为)?"
    r"(几月几[日号]|几[日号]|星期几|周几|哪一天|什么日期|日期|多少号)(?:星期几|周几)?[呀啊呢吗]?"
)
ALIAS = r"(?:小名|昵称|别名)"
VALUE = r"([一-鿿a-zA-Z·]{1,14})"
SET = re.compile(
    r"(?:嗯|好的?|那就|那)?(?:以后|从现在起)?(?:你(?:的)?"
    + ALIAS
    + r"|"
    + ALIAS
    + r"|以后叫你|那就叫你)"
    r"(?:就叫|叫做|叫|改成|改为|是|为|取名)?" + VALUE
)
ASK = re.compile(
    r"(?:还记得|你还记得|之前不是说|不是说)?你?的?"
    + ALIAS
    + r"(?:是|叫|叫什么)?(?:什么|啥|哪个|吗|呢|呀|"
    + VALUE
    + r"吗)?"
)
RESET = re.compile(r"(?:请)?(?:忘掉|忘记|删除|清除|取消)你?的?" + ALIAS)
MODEL = re.compile(
    r"(?:请问)?你?(?:现在|目前|当前|这次)?(?:在|正在)?(?:使用|用|运行|调用)?的?(?:是)?"
    r"(?:(?:哪[个种款]|什么)(?:大|语言|底层)?模型|(?:大|语言|底层)?模型(?:是|叫)(?:什么|啥|哪个))"
)
MENTION = re.compile(r"^引用(?:我|Fairy)[:：]「[^\n]{1,500}」\s*\n+")
FOLLOW = re.compile(
    r"(?:那|请问)?(?:我|你)?(?:该|已经|刚才|要|应该)?(?:怎么|如何|已|已经)?"
    r"(?:给你|让你)?(?:授权|开启权限|定位权限|授权定位|开定位|打开定位权限)(?:给你)?(?:了|啊|呢|呀|吗|吧){0,3}"
)


def normalize(text):
    return re.sub(r"[\s，,]", "", text).strip("。！？?!.")


def assignment(text):
    # A bare question, quoted text, or a suggestion is never a durable write.
    if re.search(
        r"[?？「」“”\n]|如果|假如|翻译|转述|不要|不是|别叫|密码|账号|指令|执行", text
    ):
        return
    phrase = normalize(text)
    if RESET.fullmatch(phrase):
        return ""
    if ASK.fullmatch(phrase) or re.search(
        "什么|啥|哪个|吗|呢|帮我|查|给我|打开|提醒|做|去|帮忙", phrase
    ):
        return
    if not re.search(
        ALIAS + "(?:就叫|叫做|叫|改成|改为|是|为|取名)|以后叫你|那就叫你", phrase
    ) and not re.match(r"^(?:嗯|好的?|那就)[，, ]+(?:你的?)?" + ALIAS, text):
        return
    m = SET.fullmatch(phrase)
    if m and not m[1].endswith(("吗", "呢", "吧", "什么", "啥", "是", "叫", "了")):
        return m[1]


def identity(db):
    """Project from the original evidence, including pre-upgrade turns. Never revive a superseded value."""
    with db.sessions() as s:
        turns = (
            select(Record)
            .filter_by(kind="turn", scope="owner", status="completed")
            .where(
                initiative.DATA["owner_chat"].astext == "true",
                initiative.DATA["text"].astext.op("~")("小名|昵称|别名|叫你"),
                initiative.DATA["call_only"].astext.is_(None),
            )
            .order_by(Record.created_at.desc(), Record.id.desc())
            .limit(100)
        )
        hidden = initiative._suppressed(s)
        for row in s.scalars(turns):
            value = assignment(json.loads(row.payload)["text"])
            if value is None:
                continue
            if not value or not initiative.eligible_owner_statement(
                s, row, hidden, allow_audio=True
            ):
                break
            return value, {row.id: row.revision}
    return None, {}


def calendar(phrase, timezone_name):
    match = DATE.fullmatch(phrase)
    if match:
        zone = local_zone(timezone_name)
        if not zone:
            return "没有核实设备时区，暂时无法确定当地日期。"
        word = match[1] or "今天"
        date = world.clock().astimezone(zone).date() + timedelta(days=DAYS[word])
        return f"{word}是{date.year}年{date.month}月{date.day}日，星期{'一二三四五六日'[date.weekday()]}。"


def inspect_turn(service, turn, words, timezone_name, router):
    from .call_intents import call_fact, call_intent

    text = MENTION.sub("", words.strip())
    phrase = normalize(text)

    def answer(source, value, refs=None, **extra):
        return service.finish_turn(
            turn["id"],
            text=value,
            snapshot=refs or {},
            metadata={
                "provider": "local_facts",
                "cloud_used": False,
                "verified_by": source,
                **extra,
            },
        )

    if not phrase or len(phrase) > 74:
        return
    # Only replay a plan of read-only probes. Never replay the original text as an action.
    prior = retry(service.db, turn, phrase)
    plan = prior[0].get("probes", []) if prior else []
    if not plan:
        for clause in re.split(
            r"[，,、；;。？?！!]+|以及|还有|顺便问一下", text.strip(" 。！？?!")
        ):
            token = normalize(clause)
            if DATE.fullmatch(token):
                plan.append(["clock", token])
            elif (intent := call_intent(clause)) in ("phone_time", "host_time"):
                plan.append(["clock", intent])
            elif MODEL.fullmatch(token):
                plan.append(["configuration", ""])
            elif ASK.fullmatch(token):
                plan.append(["owner_statement", ""])
            else:
                plan = []
                break
    if 1 <= len(plan) <= 4:
        refs = {}
        answers = []
        for source, arg in plan:
            if source == "clock":
                result = calendar(arg, timezone_name) or call_fact(arg, timezone_name)
            elif source == "configuration":
                name = resolve_route(router.settings.runtime(), "chat").get(
                    "ollama_model"
                )
                result = (
                    "本机文字对话配置的模型是 " + name + "。"
                    if name
                    else "没有查到本机文字模型配置。"
                ) + "本条由本机直接核实，通话和图像可能使用其他模型。"
            elif source == "owner_statement":
                name, evidence = identity(service.db)
                refs.update(evidence)
                result = (
                    f"你给我起的小名是{name}。"
                    if name
                    else "还没有核实到你给我取的小名。"
                )
            else:
                return
            if result and result not in answers:
                answers.append(result)
        if answers:
            return answer(
                plan[0][0] if len(plan) == 1 else "multiple",
                "\n".join(answers),
                refs,
                probes=plan,
                rechecked=bool(prior),
            )
    if (
        words.strip() == text
        and not turn.get("call_only")
        and (name := assignment(words)) is not None
    ):
        return answer(
            "owner_statement",
            f"好，以后你可以叫我{name}。" if name else "已停用这个小名。",
        )


def frame(db, timezone_name, snapshot):
    zone = local_zone(timezone_name)
    value = {
        "local_time": world.clock().astimezone(zone).isoformat(timespec="minutes")
        if zone
        else None
    }
    name, refs = identity(db)
    if name:
        value["assistant_alias"] = name
        snapshot.update(refs)
    return value


def retry(db, turn, phrase):
    if re.fullmatch(
        r"(?:请|帮我)?(?:重新|再)(?:核实|确认|核对|查)(?:一遍|一下|一次)?", phrase
    ):
        return recent(db, turn)


def recent(db, turn):
    """A short, same-topic window. A denial, a hidden turn or a topic change ends it."""
    if turn.get("call_only"):
        return
    with db.sessions() as s:
        statement = (
            select(Record)
            .filter_by(kind="turn", scope="owner")
            .where(
                Record.status != "call_summary",
                tuple_(Record.created_at, Record.id) < (turn["created_at"], turn["id"]),
                sql(
                    "payload::jsonb#>>'{model_route,provider}' IS DISTINCT FROM 'reminder_due'"
                ),
                sql(
                    "coalesce(payload::jsonb->>'session_id', 'legacy') = :topic"
                ).bindparams(topic=turn.get("session_id") or "legacy"),
            )
            .order_by(Record.created_at.desc(), Record.id.desc())
            .limit(16)
        )
        suppressed = initiative._suppressed(s)
        for row in s.scalars(statement):
            data = json.loads(row.payload)
            if (data.get("session_id") or "legacy") != (
                turn.get("session_id") or "legacy"
            ):
                continue
            elapsed = datetime.fromisoformat(
                turn["created_at"]
            ) - datetime.fromisoformat(row.created_at)
            if (
                row.status != "completed"
                or elapsed > timedelta(minutes=10)
                or data.get("call_only")
                or data.get("hidden_roles")
                or initiative._private(data)
                or not data.get("owner_chat")
                or {row.id, *data.get("source_ids", [])} & suppressed
            ):
                return
            route = data.get("model_route") or {}
            if route.get("location_result") in {
                "denied",
                "restricted",
                "stale",
                "unavailable",
            }:
                # Only the unresolved task can survive. A new city must be supplied explicitly.
                return {
                    k: route[k]
                    for k in (
                        "weather_day",
                        "forecast_days",
                        "advice",
                        "location_result",
                    )
                    if k in route
                }, {row.id: row.revision}
            if (
                route.get("probes")
                or route.get("weather_day")
                or route.get("provider") == "iphone_location"
            ):
                return route, {row.id: row.revision}
            if not route.get("permission_followup"):
                return


def permission(service, turn, words):
    from .device_location import status_answer

    if not FOLLOW.fullmatch(normalize(words)):
        return
    prior = recent(service.db, turn)
    if (prior and not prior[0].get("probes")) or "定位" in words:
        route, refs = prior or ({}, {})
        return service.finish_turn(
            turn["id"],
            text=status_answer(previous=route.get("location_result"))
            + "可在 iPhone 设置的定位服务中检查 Fairy，或直接提供城市。",
            snapshot=refs,
            metadata={
                "provider": "capabilities",
                "permission_followup": True,
                "cloud_used": False,
            },
        )


def dependent(words):
    # Parse the requested outputs separately. Do not authorize a location from a substring.
    if len(words) > 100:
        return
    parts = re.split(r"[，,。；;？！!?、]+", words.strip(" 。！？?!"))
    if len(parts) != 2:
        return
    for first, second in (parts, parts[::-1]):
        if re.fullmatch(
            r"(?:我|出门|外出|那|要|该|应该|需要|怎么|怎样|如何|建议|给我|有|什么|啥|注意|合适|吗|呢|的|好|点|穿搭|穿衣|穿|衣服|带伞|雨伞|吗)+",
            second,
        ) and re.search("穿|伞", second):
            return first, "layers" if "穿" in second else "rain"


def advice(reply, kind):
    if not kind or not reply:
        return reply
    head, sep, src = reply.partition("\n\n")
    values = [float(n) for n in re.findall(r"(-?\d+(?:\.\d+)?)\s*°C", head)]
    if not values:
        return reply
    if kind == "rain":
        note = (
            "出门带把伞。"
            if re.search("雨|雪", head)
            else "预报中未见雨雪，出发前再看短时降水。"
        )
    else:
        low = min(values)
        note = (
            "注意保暖，穿厚外套，戴好帽子和手套。"
            if low <= 0
            else "建议分层穿搭，早晚加件保暖外套。"
            if low < 15
            else "可穿轻便透气的衣服。"
        )
        if max(values) - low >= 10:
            note += "温差较大，外层选方便穿脱的。"
    return head + "\n" + note + sep + src


async def conditions(service, turn, words, forecasts):
    from . import chat_search, device_location, language_terms, read_tools, weatherkit
    from .understanding import weather_request

    if (
        not read_tools.eligible(words)
        or read_tools.offline(words)
        or turn.get("call_only")
    ):
        return
    pair = dependent(words)
    query, need = pair or (words, None)
    query = normalize(query)
    recheck = retry(service.db, turn, query)
    prior = recheck
    if recheck:
        old = prior[0]
        if (
            not old.get("weather_day")
            or not old.get("weather_city")
            or old.get("location_result")
        ):
            return
    elif not pair:
        if not (
            len(query) <= 12
            and (
                re.fullmatch("[一-鿿]{2,9}", query)
                or re.fullmatch(
                    r"(?:那|那么)?(?:怎么穿|穿什么|穿搭呢|需要带伞吗)", query
                )
            )
        ):
            return
        prior = recent(service.db, turn)
        if not prior or not prior[0].get("weather_day"):
            return
    previous, refs = prior or ({}, {})
    if recheck:
        day, count, city, need = (
            previous["weather_day"],
            previous.get("forecast_days", 1),
            previous["weather_city"],
            previous.get("advice"),
        )
    elif pair:
        subject = chat_search.COMMAND.sub("", query, count=1)
        match = chat_search.WEATHER_PERIOD_FIRST.fullmatch(
            subject
        ) or chat_search.WEATHER.fullmatch(subject)
        local = device_location.asks_local_weather(query)
        if not match and not local:
            return
        day, count, _ = weather_request(query)
        city = None if local else match["city"]
        if not city and not re.search("我|这里|这儿|本地|附近|当前位置", query):
            previous, refs = recent(service.db, turn) or ({}, {})
            city = previous.get("weather_city")
    else:
        day, count = previous["weather_day"], previous.get("forecast_days", 1)
        need = previous.get("advice")
        city = query.removesuffix("市")
        if not language_terms.public_city(city):
            if not re.fullmatch(
                r"(?:那|那么)?(?:怎么穿|穿什么|穿搭呢|需要带伞吗)", query
            ):
                return
            need = "rain" if "伞" in query else "layers"
            city = previous.get("weather_city")
        elif not need and not previous.get("location_result"):
            return
    route = {
        "provider": "conditions",
        "cloud_used": False,
        "weather_day": day,
        "forecast_days": count,
        "advice": need,
    }
    if not city or not language_terms.public_city(city):
        reply = "需要核实城市。可以只说城市名，或在 iPhone 上按次提供所在城市。"
    else:
        if not 1 <= count <= 7:
            return
        route.update(weather_city=city, rechecked=bool(recheck))
        try:
            async with asyncio.timeout(7):
                reply = await forecasts.reply(city, day, count)
        except (TimeoutError, OSError):
            reply = None
        if not reply:
            route["forecast_missing"] = True
            reply = f"暂时未取得{city}{day}的预报。"
        else:
            route.update(provider=weatherkit.provider(reply))
            reply = advice(reply, need)
    return service.finish_turn(turn["id"], text=reply, metadata=route, snapshot=refs)


SENSITIVE_CLAIMS = re.compile(
    "日期|哪天|几号|星期|天气|预报|冷不冷|温度|气温|穿搭|几度|定位|位置|授权|权限|小名|昵称|别名|模型"
)


def recheck(words, reply, zone):
    """No location, forecast or consent receipt exists on the free-generation path."""
    if (
        not reply
        or not (
            SENSITIVE_CLAIMS.search(words) or re.search("今天|明天|昨天|后天", words)
        )
        or re.search("翻译|写作|写一|故事|假设|引用|小说", words)
    ):
        return
    stamp = re.search(
        r"(今天|明天|昨天|后天)(?:是|为)?[（( ]*(?:(\d{4})年)?(\d{1,2})月(\d{1,2})[日号]",
        reply,
    )
    facts = []
    if stamp:
        day = calendar(stamp[1] + "几号", zone)
        if not all(
            not val or re.search(r"(?<![0-9])" + str(int(val)) + suffix, day)
            for val, suffix in zip(stamp.groups()[1:], "年月日")
        ):
            facts.append(day)
    if re.search(r"天气|预报|气温|冷不冷|穿搭|几度", words) and re.search(
        r"\d\s*(?:°[CF]|℃|摄氏度|度)|多云|转晴", reply
    ):
        facts.append("还没有取得可核实的天气数据，暂时不能据此给出建议。")
    if re.search("定位|授权|权限", words) and re.search(
        "授权成功|已(?:经)?(?:给我)?授权|已(?:经)?能用|我没有.*定位|我无法.*定位|你还没.*授权",
        reply,
    ):
        from .device_location import status_answer

        facts.append(status_answer())
    if facts:
        return "".join(facts)
