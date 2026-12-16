"""Owner-granted, host-bound, revision-fenced single-catalogue book lookups."""
from datetime import datetime
import hashlib
import re
import secrets
from typing import Literal

from fastapi import Depends, Header
from pydantic import BaseModel, ConfigDict, Field

from . import desktop_control, resource_gate as gate
from .home import _change, _rows
from .home_routes import private
from .initiative import DATA
from .service import fail
from .store import Record, view

ACTIVE = ("queued", "leased", "running")
BOOK = re.compile(r"(?:请|帮我|麻烦你|再)*(?P<remote>(?:用|到|在|让)(?:已配对的)?另(?:一)?台\s*Mac(?:上)?)?\s*"
                  r"(?:查(?:一下|下)?(?:书目|家里(?:有没有|是否有))?|看看家里有没有)"
                  r"\s*《([^《》\x00-\x1f]{1,120})》[？?!！。]*", re.I)


class PeerModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PairBooks(PeerModel):
    name: str = Field(pattern=r"^[\w .-]{1,30}$")
    token_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    catalog: str = Field(pattern=r"^[0-9a-f]{32}$")


class BookMatch(PeerModel):
    isbn: str = Field(pattern=r"^(?:[0-9]{9}[0-9X]|[0-9]{13})?$")
    edition: str = Field(pattern=r"^[第0-9年月版次印刷修订增补. -]{0,24}$")


class StartBooks(PeerModel):
    id: str = Field(max_length=36)
    lease: str = Field(pattern=r"^[a-f0-9]{32}$")


class BookReceipt(PeerModel):
    id: str = Field(max_length=36)
    status: Literal["completed", "unknown", "blocked"]
    matches: list[BookMatch] = Field(max_length=5)


def paired(s):
    from .embodiment import require_active

    return list(s.scalars(_rows("resource_peer", "active").where(
        DATA["host"].astext == gate.host(), DATA["epoch"].astext == str(require_active(s)))))


def operations(pid):
    return _rows("resource_lookup").where(DATA["peer"].astext == pid)


def valid(s, data):
    return (datetime.fromisoformat(data["expires"]) > gate.clock()
            and desktop_control.state(s) == (False, data["desktop_revision"])
            and gate.source_live(s, data))


def _discard(row, reason):
    _change(row, reason, matches=[], title="", lease=None, started=row.status == "running")


def _show(row):
    job = view(row)
    if row.status == "completed":
        lines = ["、".join(y for y in (x["edition"], x["isbn"]) if y) or "版本未知"
                 for x in job.get("matches", [])]
        if not lines:
            return "已核对另一台 Mac 的指定书目，未查到同名书。"
        return ("指定书目有同名记录，" + "。".join(lines) + "。请对照封底书号核实版本。")
    return {
        "leased": "指定书目已接到任务，待核查。",
        "running": "已派发书目核查，待回执，暂不重复查询。",
        "unknown": "查书结果待核实，未重复执行。",
        "cancelled": "查书已取消。已派发的读取可能发生，后续不再使用结果。",
        "blocked": "协作端未能核实指定书目，请检查当地文件。",
    }.get(row.status, "已登记查书任务，等待指定 Mac 在线后核对书目。")


def chat(db, turn, text):
    match = BOOK.fullmatch(text)
    if not match and text not in ("查看查书结果", "取消查书", "查书结果呢"):
        return None
    if match and not match["remote"]:
        return "需要在已配对的另一台 Mac 上核对书目。请明确说「用另一台 Mac 查书目《书名》」，只会传递书名。"
    with db.tx() as s:
        stamp = gate.require(s)
        peers = paired(s)
        if len(peers) != 1:
            return "请先配对一台允许查询书目的 Mac，尚未发送书名。"
        pid = peers[0].id
        topic = turn.get("session_id") or "legacy"
        statement = operations(pid).where(DATA["topic"].astext == topic)
        if match:
            statement = statement.where(DATA["title"].astext == match[2],
                                        Record.status.in_((*ACTIVE, "unknown")))
        row = s.scalar(statement.limit(1))
        if row and row.status in ACTIVE and not valid(s, view(row)):
            _discard(row, "unknown" if row.status == "running" else "cancelled")
            return _show(row)
        if row and text == "取消查书" and row.status in ACTIVE:
            _discard(row, "cancelled")
        if match and not row:
            job = {**stamp, "peer": pid, "title": match[2], "turn_id": turn["id"], "topic": topic,
                   "expires": gate.expires(86400), "source_ids": [turn["id"], turn["evidence_id"]]}
            if not gate.source_live(s, job):
                fail(409, "resource_source_withdrawn")
            row = db.add(s, "owner", "resource_lookup", job, status="queued")
        if not row or not gate.source_live(s, view(row)):
            return "本次对话暂无可用的查书记录。"
        return _show(row)


def register(app, owner_router, db, busy):
    @owner_router.post("/peers")
    def pair(body: PairBooks):
        with db.tx() as s:
            stamp = gate.require(s)
            stamp.pop("desktop_revision")
            if paired(s) or s.scalar(_rows("resource_peer").where(
                    (DATA["catalog"].astext == body.catalog) | (DATA["token_hash"].astext == body.token_hash))):
                fail(409, "pairing_already_used")
            row = db.add(s, "owner", "resource_peer", {**body.model_dump(), **stamp})
            return {"id": row.id, "name": body.name, "action": "books.lookup"}

    @owner_router.delete("/peers/{rid}")
    def revoke(rid: str):
        with db.tx() as s:
            peer = gate.get(s, rid, "resource_peer")
            _change(peer, "revoked")
            for job in s.scalars(operations(rid)):
                _discard(job, "revoked")
        return {"status": "revoked"}

    def authenticate(authorization: str = Header("")):
        if not re.fullmatch(r"Bearer fp_[\w-]{43}", authorization, re.ASCII):
            fail(401, "invalid_peer_token")
        return hashlib.sha256(authorization[7:].encode()).hexdigest()

    def identify(s, digest):
        peer = s.scalar(_rows("resource_peer", "active").where(DATA["token_hash"].astext == digest))
        if not peer:
            fail(401, "invalid_peer_token")
        gate.require(s, view(peer))
        return peer

    # Peer credentials are deliberately outside the chat and device auth realms.
    @app.post("/v2/peer/poll", dependencies=[Depends(private)])
    def poll(digest=Depends(authenticate)):
        with db.tx() as s:
            peer = identify(s, digest)
            if busy():
                return {"status": "busy"}
            query = operations(peer.id).where(Record.status.in_(ACTIVE)).order_by(None).order_by(Record.created_at)
            for row in s.scalars(query):
                data = view(row)
                if not valid(s, data):
                    _discard(row, "unknown" if row.status == "running" else "cancelled")
                    continue
                job = {"id": row.id, "action": "books.lookup", "catalog": view(peer)["catalog"]}
                if row.status == "running":
                    # No second lease after the peer committed to reading this catalogue.
                    return {**job, "status": "reconcile"}
                if row.status == "leased" and datetime.fromisoformat(data["until"]) > gate.clock():
                    return {"status": "busy"}
                _change(row, "leased", lease=secrets.token_hex(16),
                        until=min(gate.expires(25), data["expires"]))
                return {**job, **{k: view(row)[k] for k in ("lease", "until", "title", "status")}}
            return {"status": "idle"}

    def claimed(s, rid, digest):
        peer = identify(s, digest)
        row = gate.get(s, rid, "resource_lookup")
        if view(row).get("peer") != peer.id or not valid(s, view(row)):
            fail(409, "book_lease_lost")
        return row

    @app.post("/v2/peer/start", dependencies=[Depends(private)])
    def start(body: StartBooks, digest=Depends(authenticate)):
        with db.tx() as s:
            row = claimed(s, body.id, digest)
            data = view(row)
            if (row.status != "leased" or data["lease"] != body.lease
                    or datetime.fromisoformat(data["until"]) <= gate.clock()):
                fail(409, "book_lease_lost")
            if busy():
                _change(row, "queued", lease=None)
                return {"status": "busy"}
            _change(row, "running", lease=None)
            return {"status": "running"}

    @app.post("/v2/peer/receipt", dependencies=[Depends(private)])
    def receipt(body: BookReceipt, digest=Depends(authenticate)):
        with db.tx() as s:
            row = claimed(s, body.id, digest)
            found = [item.model_dump() for item in body.matches]
            if row.status == body.status and view(row).get("matches") == found:
                return {"status": row.status}
            if row.status != "running" or found and body.status != "completed":
                fail(409, "book_lease_lost")
            _change(row, body.status, matches=found)
            return {"status": row.status}
