"""Optional APNs wake-up for a recent, still eligible proactive chat message."""

from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import subprocess
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select, update

from . import apple_services, initiative
from .store import Event, Record


def _id(name):
    return str(uuid5(NAMESPACE_URL, "fairy:initiative:" + name))


def _installations(s):
    return s.scalars(select(Record).where(Record.scope == "push_private", Record.kind == "installation",
                                          Record.status == "active")).all()


def register(db, device_id, environment, token, scheduled=None):
    # All writes, including device updates, serialize with queue claims.
    with db.tx() as s:
        rid = _id(device_id)
        values = dict(token=token, environment=environment)
        if scheduled is not None:
            values["scheduled"] = scheduled
        payload = json.dumps(values, sort_keys=True)
        for stale in _installations(s):
            if stale.id != rid and json.loads(stale.payload).get("token") == token:
                _remove(s, stale)
        row = s.get(Record, rid)
        if row and row.payload == payload:
            return
        stamp = datetime.now(timezone.utc).isoformat()
        if row:
            old = json.loads(row.payload)
            if old["token"] != token or old["environment"] != environment:
                row.created_at = stamp
            row.payload, row.revision = payload, row.revision + 1
        else:
            s.add(Record(id=rid, kind="installation", scope="push_private", revision=1,
                         status="active", payload=payload, created_at=stamp))


def _remove(s, device):
    cursor = s.get(Record, _id("events:" + device.id))
    if cursor and cursor.scope == "push_private":
        s.delete(cursor)
    s.delete(device)


def unregister(db, device_id):
    with db.tx() as s:
        row = s.get(Record, _id(device_id))
        if row and row.scope == "push_private":
            _remove(s, row)


def _send(cert, key, destination, packet, notification_id):
    host = "api.sandbox.push.apple.com" if destination["environment"] == "sandbox" else "api.push.apple.com"
    url = "https://" + host + "/3/device/" + destination["token"]
    body = json.dumps(packet)
    args = ["/usr/bin/curl", "--disable", "--http2", "--silent", "--max-time", "6",
            "--write-out", "\n%{http_code}"]
    headers = ["apns-push-type: alert", "apns-expiration: 0", "apns-id: " + notification_id,
               "apns-collapse-id: " + notification_id]
    if cert:
        args.extend(["--cert", cert])
        if key:
            args.extend(["--key", key])
        headers.append("apns-topic: " + os.environ.get("FAIRY_APNS_TOPIC", "io.fairy.owner"))
        for header in headers:
            args.extend(["--header", header])
        args.extend(["--data-binary", "@-", url])
    else:
        token = apple_services.token("apns", environment=destination["environment"])
        if not token:
            return "retry"
        headers.extend(["apns-topic: io.fairy.owner", "authorization: bearer " + token])
        # Device and provider tokens never enter the process list or diagnostic logs.
        body = "\n".join(["url = " + json.dumps(url), "data-binary = " + json.dumps(body),
                         *("header = " + json.dumps(header) for header in headers)]) + "\n"
        args.extend(["--config", "-"])
    try:
        result = subprocess.run(args, input=body, text=True, capture_output=True, timeout=8)
        if result.returncode == 0:
            body, status = result.stdout.rsplit("\n", 1)
            if status == "200":
                return "sent"
            if status == "410" or (status == "400" and json.loads(body).get("reason") == "BadDeviceToken"):
                return "invalid"
    except (ValueError, OSError, subprocess.TimeoutExpired):
        pass
    return "retry"


def _close_if_finished(row, receipts, devices):
    eligible = [device for device in devices if device.created_at <= row.created_at]
    if all(receipts.get(device.id, {}).get("finished") for device in eligible):
        # Completion means no targets remain. APNs acceptance is per device.
        row.status = "completed" if receipts else "skipped"
        return True
    return False


def _claim(db, now, *, configured=True):
    with db.tx() as s:
        recent = (now - initiative.DELIVERY_WINDOW).isoformat()
        pending = (Record.scope == "owner", Record.kind == "initiative_delivery",
                   Record.status == "queued")
        s.execute(update(Record).where(*pending, Record.created_at < recent)
                  .values(status="expired"))
        if not configured:
            return
        devices = _installations(s)
        queued = s.scalars(select(Record).where(*pending, Record.created_at >= recent,
                            Record.created_at <= now.isoformat())
                            .order_by(Record.created_at, Record.id)
                            .execution_options(yield_per=20))
        for row in queued:
            data = json.loads(row.payload)
            receipts = data.setdefault("attempts", {})
            if _close_if_finished(row, receipts, devices):
                continue
            if not initiative.deliverable(s, data["turn_id"], now=now):
                continue
            for device in devices:
                if device.created_at > row.created_at:
                    continue
                previous = receipts.get(device.id, {})
                if previous.get("finished") or previous.get("after", "") > now.isoformat():
                    continue
                attempts = previous.get("count", 0) + 1
                receipts[device.id] = {"count": attempts, "after": (now + timedelta(seconds=min(900, 30 * 2 ** min(5, attempts)))).isoformat()}
                row.payload = json.dumps(data)
                packet = {"aps":{"alert":{"title":"Fairy", "body":"Fairy 给你发来一条消息。"}, "sound":"default", "mutable-content":1},
                          "session_id":data["session_id"], "initiative_id":data["turn_id"]}
                return row.id, device.id, device.revision, json.loads(device.payload), packet, attempts


def deliver_pending(db, events_only=False):
    cert, key = os.environ.get("FAIRY_APNS_CERT_FILE"), os.environ.get("FAIRY_APNS_KEY_FILE")
    if not cert or not Path(cert).is_file():
        cert = None
    configured = bool(cert or apple_services.settings("apns"))
    claim = None if events_only else _claim(db, datetime.now(timezone.utc), configured=configured)
    if claim is None:
        if configured:
            _deliver_event(db, cert, key)
        return
    rid, did, revision, destination, packet, attempts = claim
    result = _send(cert, key, destination, packet, _id(rid + did))
    if result == "retry":
        return
    with db.tx() as s:
        device = s.get(Record, did)
        if result == "invalid" and device and device.revision == revision and json.loads(device.payload) == destination:
            _remove(s, device)
        row = s.get(Record, rid)
        if row and row.status == "queued":
            data = json.loads(row.payload)
            entry = data.get("attempts", {}).get(did, {})
            if entry.get("count") == attempts:
                entry["finished"] = True
                entry["result"] = result
                _close_if_finished(row, data["attempts"], _installations(s))
                row.payload = json.dumps(data)


def _event_packet(s, event, destination, now):
    """Recheck the referenced record before each attempt. Never send titles or message bodies."""
    data = json.loads(event.payload)
    row = s.get(Record, data["id"])
    if not row or row.scope != "owner":
        return
    current = json.loads(row.payload)
    if event.type == "agent.delivered":
        if (row.kind != "agent_work" or row.status != "done" or not current.get("deliver")
                or row.revision != data.get("revision")
                or initiative._pause_reason(initiative._prefs(s), now, s, allow_chat=False)):
            return
        for rid, revision in current.get("basis", {}).items():
            referenced = s.get(Record, rid)
            if (not referenced or referenced.revision != revision
                    or json.loads(referenced.payload).get("hidden_roles")):
                return
        if source := current.get("source"):
            original = s.get(Record, source[0])
            delivery = s.get(Record, current.get("delivery_id"))
            if (not original or original.scope != "owner" or original.status != "completed"
                    or original.revision != source[1] or not delivery or delivery.status != "completed"
                    or delivery.scope != "owner"):
                return
            origin = json.loads(original.payload)
            sent = json.loads(delivery.payload)
            sid = origin.get("session_id") or "legacy"
            topic = s.get(Record, sid)
            if (origin.get("hidden_roles") or origin.get("retried_by") or sent.get("hidden_roles") != ["user"]
                    or sent.get("source_ids") != [original.id] or sent.get("session_id") != sid
                    or (sid != "legacy" and not topic) or topic and topic.status != "active"):
                return
        fields = dict(route="agent", id=row.id)
        body = "有新的核实结果，请到任务中心查看。"
    elif event.type == "card.reminder_due":
        due = initiative._instant(data["remind_at"])
        if (row.kind != "card" or row.status != "active" or not current.get("reminded_at")
                or not due or not timedelta() <= now - due <= timedelta(minutes=5)
                or current.get("acknowledged_at") or current.get("remind_at") != data["remind_at"]
                or initiative._instant(destination["scheduled"].get(row.id)) == due):
            return
        fields = dict(route="cards", id=row.id, due=data["remind_at"])
        body = "有提醒到时间了。"
    elif event.type == "approval.proposed":
        expiry = initiative._instant(current.get("expires_at"))
        if (row.kind != "approval" or row.status != "active" or current.get("decision") is not None
                or not expiry or expiry <= now):
            return
        fields = dict(route="approvals", id=row.id, revision=row.revision)
        body = "有一项操作等待你确认。"
    else:
        if (row.kind != "home_task" or row.status != data.get("status")
                or row.status not in ("completed", "awaiting_approval") or row.revision != data.get("revision")
                or current.get("kind") == "explore"
                or initiative._pause_reason(initiative._prefs(s), now, s, allow_chat=False)):
            return
        from .home_tasks import _public
        if _public(s, row).get("code") == "source_revoked":
            return
        fields = dict(route="tasks", id=row.id)
        body = "你安排的任务已完成。" if row.status == "completed" else "有任务需要你确认。"
    return dict(aps={"alert": {"title":"Fairy", "body":body}, "sound":"default", "mutable-content":1}, **fields)


def _next_event(db, now):
    with db.tx() as s:
        devices = [d for d in _installations(s) if "scheduled" in json.loads(d.payload)]
        if not devices:
            return
        cutoff = (now - timedelta(minutes=5)).isoformat()
        # Keep a single delivery cursor per installation, outside owner-visible history.
        for device in devices:
            target = json.loads(device.payload)
            key = _id("events:" + device.id)
            cursor = s.get(Record, key)
            state = json.loads(cursor.payload) if cursor else {}
            if state.get("after", "") > now.isoformat():
                continue
            seq = state.get("seq", 0)
            events = s.scalars(select(Event).where(
                Event.seq > seq, Event.scope == "owner", Event.created_at >= max(cutoff, device.created_at),
                Event.created_at <= now.isoformat(),
                Event.type.in_(("agent.delivered", "card.reminder_due", "approval.proposed", "home.task_changed"))
            ).order_by(Event.seq).limit(64))
            for event in events:
                if not cursor:
                    cursor = Record(id=key, kind="event_cursor", scope="push_private", revision=1,
                                    status="active", payload="{}", created_at=now.isoformat())
                    s.add(cursor)
                packet = _event_packet(s, event, target, now)
                if not packet:
                    cursor.payload = json.dumps({"seq":event.seq})
                    continue
                after = (now + timedelta(seconds=20)).isoformat()
                cursor.payload = json.dumps({"seq":event.seq-1, "after":after})
                return key, device.id, device.revision, target, event.seq, packet, cursor.payload


def _deliver_event(db, cert, key):
    claim = _next_event(db, datetime.now(timezone.utc))
    if not claim:
        return
    cid, did, revision, target, seq, packet, fence = claim
    result = _send(cert, key, target, packet, _id(f"{did}:{seq}"))
    if result == "retry":
        return
    with db.tx() as s:
        cursor = s.get(Record, cid)
        if cursor and cursor.payload == fence:
            cursor.payload = json.dumps({"seq":seq, "result":result})
        device = s.get(Record, did)
        if result == "invalid" and device and device.revision == revision and json.loads(device.payload) == target:
            _remove(s, device)
