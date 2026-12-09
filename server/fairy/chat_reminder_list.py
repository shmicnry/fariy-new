"""Answer explicit owner questions about scheduled cards from their current state."""
import re
import unicodedata
from datetime import datetime, timedelta

from sqlalchemy import text as sql

from .chat_reminders import local_zone


LIST = re.compile(r"(?:请|帮我|请帮我)?(?:看看|看一下|查一下|列出|查查)?(?:我|我的)?"
                  r"(?P<when>今天|明天|接下来|最近|目前|现在)?(?:我)?(?:还有|都有|有|还剩|的)?"
                  r"(?:哪些|什么|几个|多少个)?(?:待办提醒|提醒)(?:有哪些|有什么|列表|吗|呢)?")
NEXT = re.compile(r"(?:我的?)?下(?:一条|一个|次)提醒(?:是(?:什么|什么时候|几点)|呢)?")


def answer_if_requested(service, question, timezone_name):
    phrase = unicodedata.normalize("NFKC", question).strip().rstrip("?!。 ").strip()
    upcoming = NEXT.fullmatch(phrase)
    listing = LIST.fullmatch(phrase)
    if not (listing or upcoming) or phrase == "提醒":
        return None
    zone = local_zone(timezone_name)
    if zone is None:
        return "我没认出设备的时区。请检查时区后再问我。", {}
    now = datetime.now(zone)
    period = listing["when"] if listing else None
    start = now
    end = None
    if period in ("今天", "明天"):
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if period == "明天":
            start = midnight + timedelta(days=1)
        end = midnight + timedelta(days=1 if period == "今天" else 2)
    with service.db.sessions() as session:
        rows = session.execute(sql("""
            SELECT id, revision, payload::jsonb->>'title' AS title,
                   (payload::jsonb->>'remind_at')::timestamptz AS due
            FROM records WHERE scope='owner' AND kind='card' AND status='active'
              AND payload::jsonb->>'subtype' IN ('reminder','anniversary')
              AND payload::jsonb->>'reminded_at' IS NULL
              AND (payload::jsonb->>'remind_at')::timestamptz >= :start
              AND (CAST(:end AS timestamptz) IS NULL OR (payload::jsonb->>'remind_at')::timestamptz < :end)
            ORDER BY due, id LIMIT :limit
        """), {"start": start, "end": end, "limit": 1 if upcoming else 11}).all()
    label = period if period in ("今天", "明天") else "接下来"
    if not rows:
        return f"{label}没有安排提醒。", {}
    snapshots = {r.id: r.revision for r in rows[:10]}
    lines = [f"{r.due.astimezone(zone):%m月%d日 %H:%M}　{r.title}" for r in rows[:10]]
    if upcoming:
        return f"下一个提醒是 {lines[0]}。", snapshots
    heading = f"{label}的提醒，按时间排好了" if len(rows) <= 10 else f"{label}最早的十条提醒"
    return heading + "：\n" + "\n".join(lines), snapshots
