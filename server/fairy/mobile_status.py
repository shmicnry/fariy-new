"""Owner-scoped mobile inbox and operational status."""
import json
import os
import shutil
from pathlib import Path
from urllib.parse import urlsplit

import psutil
from fastapi import HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .store import Event, Record
from .worker import read_status


class ReadThrough(BaseModel):
    through: int = Field(ge=0)


NOTICE_TYPES = {
    "approval.proposed": ("urgent", "操作待确认"),
    "card.reminder_due": ("normal", "Fairy 提醒"),
    "worker.degraded": ("urgent", "后台任务异常"),
}


def video_room():
    value = os.getenv("FAIRY_VIDEO_ROOM_URL", "").strip()
    try:
        url = urlsplit(value)
        if url.scheme == "https" and url.hostname and not url.username and not url.password:
            return value
    except ValueError:
        pass
    return None


def register_mobile_status(api, db, state_dir):
    notices = select(Event).where(Event.scope == "owner", Event.type.in_(NOTICE_TYPES))
    cursor_query = select(Record).where(Record.scope == "owner", Record.kind == "mobile_inbox_cursor")

    @api.get("/notifications")
    def notifications(before: int | None = Query(default=None, gt=0)):
        with db.sessions() as session:
            cursor = session.scalar(cursor_query)
            through = json.loads(cursor.payload)["through"] if cursor else 0
            unread = session.scalar(select(func.count()).select_from(
                notices.where(Event.seq > through).subquery()
            ))
            page = notices.where(Event.seq < before) if before else notices
            rows = session.scalars(page.order_by(Event.seq.desc()).limit(51)).all()
            items = []
            for event in rows[:50]:
                level, title = NOTICE_TYPES[event.type]
                payload = json.loads(event.payload)
                items.append({
                    "id": event.seq, "created_at": event.created_at,
                    "category": event.type, "level": level, "title": title,
                    "body": payload.get("title") or payload.get("error") or title,
                    "read": event.seq <= through,
                })
            return {"items": items, "unread": unread, "next": rows[49].seq if len(rows) > 50 else None}

    @api.post("/notifications/read")
    def mark_read(body: ReadThrough):
        with db.tx() as session:
            latest = session.scalar(notices.with_only_columns(func.max(Event.seq))) or 0
            cutoff = min(body.through, latest)
            cursor = session.scalar(cursor_query)
            if cursor is None:
                db.add(session, "owner", "mobile_inbox_cursor", {"through": cutoff})
            elif json.loads(cursor.payload)["through"] < cutoff:
                cursor.payload = json.dumps({"through": cutoff})
            else:
                cutoff = json.loads(cursor.payload)["through"]
        return {"through": cutoff}

    @api.get("/health")
    def server_health():
        path = Path(os.getenv("FAIRY_DATA_ROOT") or state_dir).absolute()
        while not path.exists():
            path = path.parent
        disk = shutil.disk_usage(path)
        worker = read_status(state_dir) or {"alive": False, "status": "missing"}
        return {"cpu_percent": psutil.cpu_percent(interval=0.1),
                "memory_percent": psutil.virtual_memory().percent,
                "disk_percent": round(100 * disk.used / disk.total, 1),
                "api": "running", "worker": worker["status"],
                "worker_alive": bool(worker.get("alive"))}

    @api.get("/video/room")
    def configured_room():
        if not (room := video_room()):
            raise HTTPException(503, "video_room_unconfigured")
        return {"url": room}
