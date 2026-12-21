"""Owner-only ranking of equivalent reads. No saved values, arguments or grants."""
from datetime import UTC, datetime, timedelta
import json
from typing import Literal, NamedTuple

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from . import embodiment, growth, initiative
from .service import fail
from .store import Record, view


class Forget(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["forget"]
    revision: int = Field(gt=0)


def _rows():
    return select(Record).filter_by(scope="method_private", kind="read_method", status="active")


def _valid(s, row, suppressed):
    if (not row or row.kind != "turn" or row.scope != "owner" or row.status != "completed"
            or row.id in suppressed):
        return False
    data = view(row)
    return (data.get("owner_chat") and data.get("media_type", "text") == "text"
            and not (data.get("call_only") or data.get("media_ref") or data.get("hidden_roles")
                     or data.get("retried_by") or initiative._private(data) or suppressed.intersection(data["source_ids"]))
            and initiative._visible_statement(s, data, suppressed))


def record(db, s, turn, trial):
    # Only in a turn or its verified work transaction. No replayed values.
    if (not trial.events or growth.settings(s)[0] == "off"
            or not _valid(s, turn, initiative._suppressed(s))):
        return
    for source, success, forecast in trial.events:
        method = source.key
        row = s.scalar(_rows().where(initiative.DATA["family"].astext == trial.family,
                                     initiative.DATA["method"].astext == method))
        old = view(row) if row else {}
        if forecast and (row is None or forecast.record != (row.id, row.revision)):
            continue  # A concurrent reset must also discard the in-flight prediction.
        same = old.get("epoch") == trial.epoch and old.get("version", "1") == source.version
        events = old["events"] if same else []
        if any(event[0] == turn.id for event in events):
            # Several tasks from one utterance cannot count as independent training.
            continue
        events.append([turn.id, turn.revision, success, forecast.prediction if forecast else None])
        if len(events) > 12:
            expired = events.pop(0)[0]
            for event in events:
                if len(event) > 3 and event[3] and expired in event[3][1]:
                    event[3] = None
        data = dict(epoch=trial.epoch, family=trial.family, method=method, version=source.version, events=events)
        if row:
            row.revision += 1
            row.payload = json.dumps(data)
        else:
            db.add(s, "method_private", "read_method", data)


class Rank(NamedTuple):
    record: tuple[str, int]
    score: int
    paused: bool
    prediction: tuple[bool, list[str]] | None


def _rank(row, events):
    wins = sum(e[2] for e in events)
    losses = len(events) - wins
    # Only two consistent, still visible observations justify a next-use prediction.
    prediction = None
    if len(events) >= 2 and events[0][2] == events[1][2]:
        prediction = events[0][2], [e[1] for e in events[:2]]
    paused = bool(prediction and not prediction[0] and events[0][0] < timedelta(minutes=15))
    rank = Rank((row.id, row.revision), wins - 2 * losses if len(events) >= 2 else 0, paused, prediction)
    return rank, wins, losses


def history(s, epoch, family=None):
    stmt = _rows()
    if family:
        stmt = stmt.where(initiative.DATA["family"].astext == family)
    rows = [(row, data) for row in s.scalars(stmt) if (data := view(row))["epoch"] == epoch]
    if not rows:
        return
    now = datetime.now(UTC)
    suppressed = initiative._suppressed(s)
    ids = {event[0] for _, item in rows for event in item["events"]}
    turns = {r.id: r for r in s.scalars(select(Record).where(Record.id.in_(ids))) if _valid(s, r, suppressed)}
    for row, data in rows:
        events = []
        for key, revision, success, *forecast in data["events"]:
            source = turns.get(key)
            if source and source.revision == revision:
                age = now - datetime.fromisoformat(source.created_at)
                if timedelta() <= age < timedelta(days=30):
                    events.append((age, key, success, forecast[0] if forecast else None))
        if not events:
            continue
        events.sort()
        recent = {e[1] for e in events}
        checks = [pred[0] == ok for _, _, ok, pred in events if pred and recent.issuperset(pred[1])]
        rank, wins, losses = _rank(row, events)
        if data["family"] == "web_list":
            # Only in-memory joins to visible source turns. Never store the hostname.
            from urllib.parse import urlsplit
            grouped = {}
            for event in events:
                card = view(turns[event[1]]).get("dynamic_card") or {}
                source = (card.get("destinations") or {}).get("source")
                if source:
                    grouped.setdefault(urlsplit(source).netloc, []).append(event)
            by_origin = {host: _rank(row, group) for host, group in grouped.items()}
            data = dict(data, by_origin=by_origin, origins={host for host, (_, n, _) in by_origin.items() if n})
            # A redesign at one source cannot suspend the method at all other sites.
            rank = rank._replace(paused=bool(by_origin) and all(v[0].paused for v in by_origin.values()))
        yield row, data, rank, wins, losses, checks


def ranking(s, epoch, tool):
    if growth.settings(s)[0] == "off":
        return {}
    versions = {method.key: method.version for method in tool.methods}
    return {data["method"]: rank for _, data, rank, *_ in history(s, epoch, tool.family)
            if versions.get(data["method"]) == data.get("version", "1")}


def project(s, registry):
    host = embodiment.authority(s)
    if not embodiment.matches(host):
        return []
    items = []
    off = growth.settings(s)[0] == "off"
    for row, data, rank, wins, losses, checks in history(s, view(host)["epoch"]):
        labels = registry.labels.get((data["family"], data["method"]))
        if data["family"] == "web_list":
            from .web_skills import describe
            labels = describe(data["method"])
        if labels and labels[2] == data.get("version", "1"):
            paused = rank.paused
            state = ("学习已关" if off else "已暂停" if paused else "观察中" if wins + losses < 2
                     else "优先参考" if wins > 2 * losses else "降低优先级")
            detail = ("已停用经验，可单独忘记" if off else "连续失败，15 分钟后可重试" if paused
                      else "近 30 天最多 12 次，仅影响同类只读查询的尝试顺序")
            if data["family"] == "web_list" and not off and not paused:
                state = "待复核" if losses else ("重复成功" if wins >= 3 else "探索中")
                detail = "只复用步骤，每次重新核对控件和条数。未保存搜索词、网址或权限。"
            items.append(dict(id=row.id, revision=row.revision, goal=labels[0], method=labels[1],
                              successes=wins, failures=losses, state=state, detail=detail,
                              trials=len(checks), matches=sum(checks)))
    return sorted(items, key=lambda item: (item["goal"], item["method"]))


def register(api, db, owner):
    @api.post("/cognition/methods/{id}", dependencies=[Depends(owner)])
    def forget(id: str, body: Forget):
        with db.tx() as s:
            epoch = embodiment.require_active(s)
            row = s.scalar(_rows().where(Record.id == id))
            if not row or view(row)["epoch"] != epoch or row.revision != body.revision:
                fail(409, "method_changed")
            s.delete(row)
        return {"ok": True}
