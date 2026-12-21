from __future__ import annotations
from datetime import datetime, timezone
from uuid import uuid4
from contextlib import contextmanager
import json
import logging
from sqlalchemy import (
    create_engine,
    Column,
    String,
    Integer,
    Text,
    UniqueConstraint,
)
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, sessionmaker


def now():
    return datetime.now(timezone.utc).isoformat()


def uid():
    return str(uuid4())


class Base(DeclarativeBase):
    pass


class Record(Base):
    __tablename__ = "records"
    id = Column(String, primary_key=True)
    scope = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False, index=True)
    revision = Column(Integer, nullable=False, default=1)
    status = Column(String, nullable=False, default="active")
    payload = Column(Text, nullable=False)
    created_at = Column(String, nullable=False)


class Event(Base):
    __tablename__ = "events"
    seq = Column(Integer, primary_key=True, autoincrement=True)
    scope = Column(String, nullable=False, index=True)
    type = Column(String, nullable=False)
    payload = Column(Text, nullable=False)
    created_at = Column(String, nullable=False)


class Request(Base):
    __tablename__ = "requests"
    id = Column(String, primary_key=True)
    scope = Column(String, nullable=False)
    key = Column(String, nullable=False)
    digest = Column(String, nullable=False)
    result = Column(Text, nullable=False)
    __table_args__ = (UniqueConstraint("scope", "key"),)


class ScopeLock(Base):
    __tablename__ = "scope_locks"
    id = Column(String, primary_key=True)
    version = Column(Integer, nullable=False, default=0)


def view(r):
    result = {
        "id": r.id,
        "scope": r.scope,
        "kind": r.kind,
        "revision": r.revision,
        "status": r.status,
        "created_at": r.created_at,
    }
    result.update(json.loads(r.payload))
    if r.kind == "turn":
        hidden = result.get("hidden_roles", [])
        route = result.get("model_route") or {}
        automatic_card = route.get("provider") == "agent_delivery" or (
            route.get("provider") == "initiative" and route.get("trigger") == "news_brief")
        if hidden and not (hidden == ["user"] and automatic_card):
            result.pop("dynamic_card", None)
        delivery = route.get("provider") == "reminder_due" or (
            route.get("provider") == "initiative" and route.get("trigger") == "todo_followup"
        )
        if hidden and not (delivery and hidden == ["user"]):
            result.pop("reminder", None)
            result.pop("card_response", None)
        if "user" in hidden:
            result["text"] = ""
            for field in ("asr_text", "media_ref", "media_type"):
                result.pop(field, None)
        if "assistant" in hidden:
            result["reply"] = None
            for key in ("reply_type", "reply_media_ref"):
                if result.get("model_route"):
                    result["model_route"].pop(key, None)
    return result


class Store:
    def __init__(self, url):
        if make_url(url).get_backend_name() != "postgresql":
            raise ValueError("postgresql_database_required")
        self.engine = create_engine(url, pool_pre_ping=True)

        from .migrations import migrate

        migrate(self.engine, Base.metadata)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.sync_home_views = None

    @contextmanager
    def tx(self, scope="owner"):
        from sqlalchemy import update

        with self.sessions.begin() as s:
            # The row update serializes writers across API and worker processes.
            s.execute(
                update(ScopeLock)
                .where(ScopeLock.id == scope)
                .values(version=ScopeLock.version + 1)
            )
            if guard := getattr(self, "guard_host", None):
                guard(s)
            yield s
        # A revoked chat or course source can also have an exported home view.
        # Refresh once, only after committing and releasing the writer connection.
        if s.info.get("sync_home_views") and self.sync_home_views is not None:
            try:
                self.sync_home_views()
            except OSError as error:
                # The worker retries the projection. The database change is durable.
                logging.getLogger(__name__).warning("Home view sync failed: %s", type(error).__name__)

    def add(self, s, scope, kind, data, status="active"):
        r = Record(
            id=uid(),
            scope=scope,
            kind=kind,
            revision=1,
            status=status,
            payload=json.dumps(data, ensure_ascii=False),
            created_at=now(),
        )
        s.add(r)
        return r

    def emit(self, s, scope, type, data):
        s.add(
            Event(
                scope=scope,
                type=type,
                payload=json.dumps(data, ensure_ascii=False),
                created_at=now(),
            )
        )
