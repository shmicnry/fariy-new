"""Answer explicit owner questions about scheduled cards from their current state."""
import re
import unicodedata
from datetime import datetime, timedelta

from sqlalchemy import text as sql

from . import expression as feedback_text
from .chat_reminders import local_zone
from .todo_groups import item


LIST = re.compile(r"(?:请|帮我|请帮我)?(?:看看|看一下|查一下|列出|查查)?(?:我|我的)?"
                  r"(?P<when>今天|明天|接下来|最近|目前|现在)?(?:我)?(?:还有|都有|有|还剩|的)?"
                  r"(?:哪些|什么|几个|多少个)?(?P<kind>待办提醒|提醒|待办事项|待办)(?:有哪些|有什么|列表|吗|呢)?")
NEXT = re.compile(r"(?:我的?)?下(?:一条|一个|次)提醒(?:是(?:什么|什么时候|几点)|呢)?")


def answer_if_requested(service, question, timezone_name):
    phrase = unicodedata.normalize("NFKC", question).strip().rstrip("?!。 ").strip()
    upcoming = NEXT.fullmatch(phrase)
    listing = LIST.fullmatch(phrase)
    if not (listing or upcoming) or phrase in ("提醒", "待办", "待办事项"):
        return None
    zone = local_zone(timezone_name)
    if zone is None:
        return feedback_text.ZONE.say(), {}, None
    now = datetime.now(zone)
    period = listing["when"] if listing else None
    todos = bool(listing and listing["kind"] in ("待办", "待办事项"))
    start = now
    end = None
    if period in ("今天", "明天"):
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if todos:
            start = midnight
        if period == "明天":
            start = midnight + timedelta(days=1)
        end = midnight + timedelta(days=1 if period == "今天" else 2)
    with service.db.sessions() as session:
        rows = session.execute(sql("""
            WITH schedules AS (
                SELECT id, revision, created_at, payload::jsonb AS p FROM records
                WHERE scope='owner' AND kind='card' AND status='active'
            ), candidates AS (
                SELECT id, revision, created_at, p->>'title' AS title,
                       CASE WHEN :todos OR p->>'reminded_at' IS NULL THEN p->>'remind_at'
                            ELSE p->>'next_remind_at' END AS stamp
                FROM schedules WHERE CASE WHEN :todos THEN p->>'subtype' = 'todo'
                    ELSE p->>'subtype' IN ('reminder','anniversary') OR p->>'todo_reminder'='true' END
            ), parsed AS (
                SELECT id, revision, created_at, title, CASE WHEN stamp ~ '^[0-9]{4}-'
                    AND pg_input_is_valid(stamp, 'timestamp with time zone') THEN stamp::timestamptz END AS due
                FROM candidates
            )
            SELECT id, revision, title, due FROM parsed
            WHERE (:all_todos OR due >= :start)
              AND (CAST(:end AS timestamptz) IS NULL OR due < :end)
            ORDER BY due, created_at, id LIMIT :limit
        """), {"start": start, "end": end, "todos": todos, "all_todos": todos and end is None,
               "limit": 1 if upcoming else 11}).all()
    label = period if period in ("今天", "明天") else "接下来"
    if not rows:
        return ("没有查到未完成的待办。" if todos else f"{label}没有安排提醒。"), {}, None
    snapshots = {r.id: r.revision for r in rows[:10]}
    lines = [(r.due.astimezone(zone).strftime("%m月%d日 %H:%M") if r.due else "未定时间") + "　" + r.title
             for r in rows[:10]]
    if todos:
        heading = "未完成的待办" + ("（前十条）" if len(rows) > 10 else "")
        group = {"state": "list", "subtype": "todo", "items": [
            item(row.id, row.revision, row.title, row.due.isoformat() if row.due else None, "list")
            for row in rows[:10]
        ]}
        if len(rows) > 10:
            group.update(truncated=True, text="只显示前 10 项，可在卡片收件箱查看全部。")
        numbered = [f"{i}. {line}" for i, line in enumerate(lines, 1)]
        return heading + "\n" + "\n".join(numbered), snapshots, group
    if upcoming:
        return f"下一个提醒是 {lines[0]}。", snapshots, None
    heading = f"{label}的提醒，按时间排好了" if len(rows) <= 10 else f"{label}最早的十条提醒"
    return heading + "：\n" + "\n".join(lines), snapshots, None
