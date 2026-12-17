"""Explicit note, save-for-review and calendar requests from the owner chat."""
import re
import unicodedata
from datetime import datetime

from sqlalchemy import text as sql

from . import expression as feedback_text
from . import chat_anniversaries
from .card_schedule import aware_time
from .chat_reminders import local_zone


NOTE = r"(?:便笺|便签|笔记|备忘录)"
APPROVAL = r"(?:待确认(?:的?事项)?|事项确认|确认卡片?)"
POLITE = r"(?:请问|麻烦|请)?(?:你)?(?:能不能|可以|能否)?(?:帮我|给我|替我)?"
COUNT = r"(?:一?[个条张份则])?"
SEPARATOR = r"[，,、：:。\s]*"
SAVE = rf"(?:保存|存下|记录|写下|记下|记|写)(?:这|那)?{COUNT}{NOTE}"
AFTER_CONFIRM = r"(?:等(?:待)?我|让我|我|先)?确认(?:一下)?(?:(?:以|之)?后(?:再)?|[,，]?再)"
CONFIRM = re.compile(
    rf"{POLITE}(?:先)?(?:(?:发起|发|创建|添加|建)?{COUNT}{APPROVAL}(?:卡片?)?{SEPARATOR}"
    rf"|{AFTER_CONFIRM}{SEPARATOR})"
)
CONFIRM_SUFFIX = re.compile(rf"[，,。\s]+{AFTER_CONFIRM}(?:保存|记下|写入)[。!！]*$")
NOTE_PREFIX = re.compile(
    rf"(?:{POLITE}(?:记录|记一下|记下|记|写下|写|保存|添加|建|创建|新建|新增|留){COUNT}{NOTE}(?:卡片?)?{SEPARATOR}"
    rf"|{NOTE}(?:卡片?)?[，,、：:\s]+)"
)
NOTE_SUFFIX = re.compile(rf"{POLITE}把(.+?)(?:记成|记到|存为|写进|存到|保存为){COUNT}{NOTE}(?:里|中)?")
LOOKUP = re.compile(
    rf"{POLITE}(?:看看|看一下|查看|查一下|查查|查询|查|列出|显示)?(?:我|我的)?"
    r"(?:最近|接下来|目前|现在|还)?(?:的|我|我有|有|都有|还有|有没有|剩下)?(?:哪些|什么|几个|几条|多少条)?"
    rf"(?P<kind>{NOTE}|纪念日|生日|{APPROVAL})(?:卡片?)?(?:有哪些|有什么|列表|清单|有几条|有几个|吗|呢)?"
)
META = re.compile(r"(?:[?？]|吗|嘛|么|是什么意思|这句话|怎么翻译|怎么说|怎么用|如何用|怎么写|怎么创建|有什么用)[。!！]*$")
RETRACT = re.compile(r"(?:算了|(?:不要|不用|别|无需|不)(?:再)?(?:保存|记录|记|写入|存)(?:了)?)[。!！]*$")
POLITE_REQUEST = re.compile(
    r"(?:请问)?你?(?:能不能|可以|可不可以|能否|能)(?:帮我|给我|替我)(.+?)(?:吗|么|嘛)[?？。！!]?"
)


def note_command(words):
    """A note payload is literal text. Never interpret a nested instruction as an action."""
    if RETRACT.search(words) or (META.search(words) and not re.search(rf"{NOTE}(?:卡片?)?[:：]", words)):
        return None
    confirm = CONFIRM.match(words)
    if confirm:
        operation = words[confirm.end():]
        requested = re.match(rf"(?:等我确认后再|确认后再)?(?:帮我)?{SAVE}{SEPARATOR}", operation)
        return ("approval", operation[requested.end():].strip()) if requested else ("unsupported", "")
    match = NOTE_PREFIX.match(words)
    if match:
        body = words[match.end():].strip()
        suffix = CONFIRM_SUFFIX.search(body)
        return ("approval", body[:suffix.start()].strip()) if suffix else ("note", body)
    suffix = NOTE_SUFFIX.fullmatch(words.rstrip("。!！"))
    if suffix:
        return "note", suffix[1].strip()
    return None


def _list_cards(service, turn, kind, timezone_name):
    # Direct notes and explicitly approved notes use separate existing stores.
    if kind in ("纪念日", "生日"):
        category, label = "anniversary", "接下来的纪念日"
        condition = "kind='card' AND p->>'subtype'='anniversary'"
        if kind == "生日":
            condition += " AND strpos(p->>'title', '生日') > 0"
            label = "接下来的生日"
    elif re.fullmatch(APPROVAL, kind):
        category, label = "approval", "待确认事项"
        condition = "kind='approval' AND p->>'decision' IS NULL AND p->>'action'='save_note'"
    else:
        category, label = "note", "最近的便笺和笔记"
        condition = "(kind='note' AND p->>'card_id' IS NULL) OR (kind='card' AND p->>'subtype'='note')"
    zone = local_zone(timezone_name)
    if category == "anniversary" and zone is None:
        return service.finish_turn(turn["id"], text=feedback_text.ZONE)
    current = datetime.fromisoformat(turn["created_at"])
    rows = []
    with service.db.sessions() as session:
        candidates = session.execute(sql(f"""
            SELECT id, revision, p, coalesce(p->>'next_remind_at', p->>'remind_at') AS due FROM (
                SELECT id, kind, revision, created_at, payload::jsonb AS p FROM records
                WHERE scope='owner' AND status='active' AND kind IN ('note', 'card', 'approval')
            ) active_records WHERE ({condition})
            ORDER BY created_at DESC, id
        """))
        for row in candidates:
            due = None
            if category != "note":
                # One invalid legacy date should not break every card lookup.
                due = aware_time(row.due if category == "anniversary" else row.p.get("expires_at"))
                if due is None or due <= current:
                    continue
            rows.append((row, due))
            if category != "anniversary" and len(rows) == 11:
                break
    if category == "anniversary":
        rows.sort(key=lambda item: item[1])
    lines = []
    for row, due in rows[:10]:
        data = row.p
        title = data.get("title") or ""
        if category == "anniversary":
            due = due.astimezone(zone)
            repeat = "（每年）" if data.get("repeat_yearly") else ""
            lines.append(f"{due:%Y年%m月%d日 %H:%M}　{title}{repeat}")
        elif category == "note":
            body = data.get("text") or ""
            lines.append((body if body.startswith(title) else f"{title}　{body}")[:240])
        else:
            lines.append(title)
    heading = label + ("（前十条）" if len(rows) > 10 else "")
    reply = "\n".join([heading, *lines]) if lines else f"没查到{label}。"
    return service.finish_turn(turn["id"], text=reply, snapshot={r.id: r.revision for r, _ in rows[:10]},
                               metadata={"provider": "cards", "cloud_used": False})


def answer_if_requested(service, turn, timezone_name=None):
    raw = turn["text"].strip()
    if not re.search(r"便笺|便签|笔记|备忘录|纪念日|生日|确认|记一下", raw):
        return None
    if turn.get("media_type") == "audio":
        raw = re.sub(r"^(?:嗯+|呃|那个)[,，。\s]+", "", raw)
    request = POLITE_REQUEST.fullmatch(raw)
    if request:
        action = note_command(request[1])
        if action and action[1]:
            raw = request[1]
    words = unicodedata.normalize("NFKC", raw).strip().rstrip("。!?").strip()
    query = LOOKUP.fullmatch(words)
    if query and query["kind"] != words:
        return _list_cards(service, turn, query["kind"], timezone_name)
    command = note_command(raw)
    if not command and not (META.search(raw) or RETRACT.search(raw)):
        # The owner can ask for a note without naming a card type. Don't steal a
        # calendar request or infer acceptance from an unrelated "确认".
        review = re.fullmatch(r"(?:这条|这个|这件事)?先(?:给|让)我确认(?:一下)?(?:后)?再保存[，,：:\s]+(.+)", raw)
        simple = re.fullmatch(r"(?:请)?(?:帮我|给我)记一下[，,：:\s]+(.+)", raw)
        if review:
            command = "approval", review[1].strip()
        elif simple and not re.search(r"提醒|记忆|待办|闹钟|起床|纪念日|生日|确认|不用记|不要记", simple[1]):
            command = "note", simple[1].strip()
    if command:
        kind, body = command
        if kind == "unsupported":
            return service.finish_turn(turn["id"], text="事项确认目前只支持确认后保存笔记。这次没有执行任何操作。")
        if gap := feedback_text.Gap.from_checks("unsaved", "便笺", {
            "正文": bool(body), "16000 字以内的正文": len(body) <= 16000,
        }):
            return service.finish_turn(turn["id"], text=gap)
        title = body.splitlines()[0].strip().rstrip("。!！")[:48] or body[:48]
        if kind == "approval":
            return service.finish_turn(turn["id"], text="已发出保存笔记的确认请求。你点同意后才会保存。",
                                       approval_request={"title": title, "text": body})
        return service.finish_turn(turn["id"], text=f"已把「{title}」记到便笺里了。",
                                   reminder={"state": "created", "subtype": "note", "title": title,
                                             "body": body, "remind_at": None})
    if not META.search(raw) and not RETRACT.search(raw):
        return chat_anniversaries.create_if_requested(service, turn, words, timezone_name)
    return None
