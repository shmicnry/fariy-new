"""Explicit owner chat commands use the same durable queue as the home panel."""

import re
from datetime import datetime, timedelta

from sqlalchemy import select, text

from . import home_library, home_tasks
from .home import check_enabled
from .home_spaces import records
from .initiative import ZONE
from .store import Record, view

STUDY = re.compile(r"(?:(今天|明天)\s*([0-2]?\d)[:：]([0-5]\d)\s*)?学习生活资料《([^《》]{1,160})》")
STATES = {
    "queued": "排队中",
    "paused": "已暂停",
    "running": "正在执行",
    "awaiting_approval": "待批准",
    "blocked": "待协助",
    "unknown": "待核实",
    "failed": "未完成",
}


def _schedule(home, match, turn_id):
    day, hour, minute, title = match.groups()
    due = None
    if day:
        now = datetime.now(ZONE)
        if int(hour) > 23:
            return "时间无效，请使用 24 小时制。", {}
        due = now.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
        if day == "明天":
            due += timedelta(days=1)
        if due <= now:
            return "这个时间已经过去了，请重新安排。", {}
    with home.db.sessions() as s:
        check_enabled(s)
        rows = s.scalars(
            select(Record)
            .where(
                Record.scope == "owner",
                Record.kind == "home_knowledge",
                Record.status == "active",
                text(
                    "COALESCE(payload::jsonb->>'space','life')='life' AND payload::jsonb->>'title'=:name"
                ).bindparams(name=title),
            )
            .limit(2)
        ).all()
        if len(rows) != 1:
            return "无法确定唯一的生活资料，请在「任务与续办」中选定原件。", {}
        row = rows[0]
    body = home_tasks.HomeTaskInput(kind="learn", knowledge_id=row.id, due_at=due)
    task = home_tasks.enqueue(home, body, "home-plan:" + turn_id)
    when = due.strftime("%m月%d日 %H:%M（上海时间）") if due else "下一轮"
    return f"已安排{when}学习《{title}》。可在「任务与续办」查看进度，编号 {task['id'][:8]}。", {
        row.id: row.revision
    }


def _pending(s):
    rows = s.scalars(
        select(Record)
        .where(
            Record.kind == "home_task",
            Record.scope == "owner",
            Record.status.in_(STATES),
            text("payload::jsonb->>'space'='life'"),
        )
        .order_by(Record.created_at.desc())
        .limit(10)
    )
    lines, refs = [], {}
    for row in rows:
        data = view(row)
        name = "自主探索" if data["kind"] == "explore" else "居家活动"
        if data.get("knowledge_id"):
            source = s.get(Record, data["knowledge_id"])
            if not source or source.status != "active":
                continue
            home_library.require_source(s, source.id, "life")
            name = "学习《" + view(source)["title"] + "》"
            refs[source.id] = source.revision
        lines.append(f"{row.id[:8]} · {name} · {STATES[row.status]} · 第 {data['checkpoint']} 步")
    return "\n".join(lines) or "生活空间目前没有待办任务。", refs


def command(home, words, turn_id):
    match = STUDY.fullmatch(words)
    if match:
        return _schedule(home, match, turn_id)
    if words not in ("看看居家任务", "你最近在家学到了什么"):
        return None
    with home.db.sessions() as s:
        check_enabled(s)
        if words == "看看居家任务":
            return _pending(s)
        lesson = s.scalar(records("home_learning", "life").order_by(Record.created_at.desc()).limit(1))
        if not lesson:
            return "还没有完成研读的生活资料。", {}
        info = view(lesson)
        source = home_library.require_source(s, info["source_ids"][0], "life")
        data = view(source)
        kind, partial = data.get("source_type"), data.get("partial")
        verified = info["verified"] and not home_library.limited_media(kind, partial)
        location = home_library.coverage_location(info["location"], kind, partial)
        verdict = "方法通过了样例验证。" if verified else "目前只保留有出处的摘录。"
        return (
            f"我读了《{info['title']}》第 {info['version']} 版。{verdict}\n"
            f"{location}\n{info['summary']}"
        ), {source.id: source.revision}
