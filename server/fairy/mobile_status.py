"""Owner-scoped mobile inbox and operational status."""
import json
import os
import shutil
from pathlib import Path
from urllib.parse import urlsplit

import psutil
from fastapi import Depends, HTTPException, Path as PathParam, Query
from pydantic import BaseModel, Field
from sqlalchemy import String, and_, cast, func, select

from .store import Event, Record, now
from .worker import read_status


class ReadThrough(BaseModel):
    through: int = Field(ge=0)


class NoticeChange(BaseModel):
    id: int
    unread: int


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


def register_mobile_status(api, db, state_dir, require_owner):
    owner = [Depends(require_owner)]
    notices = select(Event).where(Event.scope == "owner", Event.type.in_(NOTICE_TYPES))
    cursor_query = select(Record).where(Record.scope == "owner", Record.kind == "mobile_inbox_cursor")

    # Events also drive sync and auditing. A private marker stores only inbox
    # state, without copying notification content or touching its source.
    prefix = "mobile-notice:"
    marker = and_(Record.id == prefix + cast(Event.seq, String),
                  Record.scope == "inbox_private", Record.kind == "mobile_notice")
    visible = notices.outerjoin(Record, marker).where(Record.status.is_distinct_from("deleted"))

    def read_through(session):
        cursor = session.scalar(cursor_query)
        return json.loads(cursor.payload)["through"] if cursor else 0

    def is_unread(through):
        return and_(Event.seq > through, Record.id.is_(None))

    def unread_count(session, through):
        pending = visible.where(is_unread(through))
        return session.scalar(pending.with_only_columns(func.count(), maintain_column_froms=True))

    @api.get("/notifications", dependencies=owner)
    def notifications(before: int | None = Query(default=None, gt=0), read: bool | None = None):
        with db.sessions() as session:
            # One snapshot even if another device changes the badge mid-request.
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            through = read_through(session)
            unread = unread_count(session, through)
            pending = is_unread(through)
            page = visible.add_columns(pending)
            if read is not None:
                page = page.where(~pending if read else pending)
            if before:
                page = page.where(Event.seq < before)
            rows = session.execute(page.order_by(Event.seq.desc()).limit(51)).all()
            items = []
            for event, fresh in rows[:50]:
                level, title = NOTICE_TYPES[event.type]
                payload = json.loads(event.payload)
                items.append({
                    "id": event.seq, "created_at": event.created_at,
                    "category": event.type, "level": level, "title": title,
                    "body": payload.get("title") or payload.get("error") or title,
                    "read": not fresh,
                })
            return {"items": items, "unread": unread, "next": items[-1]["id"] if len(rows) > 50 else None}

    @api.post("/notifications/read", dependencies=owner)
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

    def change(seq, *, delete):
        # Store.tx serializes owner writes with the worker and other clients.
        with db.tx() as session:
            if session.scalar(notices.with_only_columns(Event.seq).where(Event.seq == seq)) is None:
                raise HTTPException(404, "notice_not_found")
            through = read_through(session)
            key = prefix + str(seq)
            state = session.get(Record, key)
            if state is None:
                if delete or seq > through:
                    session.add(Record(id=key, scope="inbox_private", kind="mobile_notice",
                                       status="deleted" if delete else "read", payload="{}", created_at=now()))
            elif state.scope != "inbox_private" or state.kind != "mobile_notice":
                raise HTTPException(409, "notice_state_conflict")
            elif state.status == "deleted":
                if not delete:
                    raise HTTPException(404, "notice_not_found")
            elif delete:
                state.status = "deleted"
                state.revision += 1
            return NoticeChange(id=seq, unread=unread_count(session, through))

    @api.post("/notifications/{id}/read", dependencies=owner)
    def read_notification(id: int = PathParam(gt=0, le=2_147_483_647)) -> NoticeChange:
        return change(id, delete=False)

    @api.delete("/notifications/{id}", dependencies=owner)
    def delete_notification(id: int = PathParam(gt=0, le=2_147_483_647)) -> NoticeChange:
        return change(id, delete=True)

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
