"""Optional APNs wake-up for a recent, still eligible proactive chat message."""

from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import subprocess
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select, update

from . import initiative
from .store import Record


def _id(name):
    return str(uuid5(NAMESPACE_URL, "fairy:initiative:" + name))


def _installations(s):
    return s.scalars(select(Record).where(Record.scope == "push_private", Record.kind == "installation",
                                          Record.status == "active")).all()


def register(db, device_id, environment, token):
    # All writes, including device updates, serialize with queue claims.
    with db.tx() as s:
        rid = _id(device_id)
        payload = json.dumps(dict(token=token, environment=environment))
        for stale in _installations(s):
            if stale.id != rid and json.loads(stale.payload).get("token") == token:
                s.delete(stale)
        row = s.get(Record, rid)
        if row and row.payload == payload:
            return
        stamp = datetime.now(timezone.utc).isoformat()
        if row:
            row.payload, row.created_at, row.revision = payload, stamp, row.revision + 1
        else:
            s.add(Record(id=rid, kind="installation", scope="push_private", revision=1,
                         status="active", payload=payload, created_at=stamp))


def unregister(db, device_id):
    with db.tx() as s:
        row = s.get(Record, _id(device_id))
        if row and row.scope == "push_private":
            s.delete(row)


def _send(cert, key, destination, packet, notification_id):
    host = "api.sandbox.push.apple.com" if destination["environment"] == "sandbox" else "api.push.apple.com"
    args = ["/usr/bin/curl", "--disable", "--http2", "--silent", "--max-time", "6", "--cert", cert,
            "--header", "apns-topic: " + os.environ.get("FAIRY_APNS_TOPIC", "io.fairy.owner"),
            "--header", "apns-push-type: alert", "--header", "apns-expiration: 0",
            "--header", "apns-id: " + notification_id, "--header", "apns-collapse-id: " + notification_id,
            "--write-out", "\n%{http_code}", "--data-binary", "@-"]
    if key:
        args.extend(["--key", key])
    try:
        result = subprocess.run([*args, "https://" + host + "/3/device/" + destination["token"]],
                                input=json.dumps(packet), text=True, capture_output=True, timeout=8)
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
                packet = {"aps":{"alert":{"title":"Fairy", "body":"Fairy 给你发来一条消息。"}, "sound":"default"},
                          "session_id":data["session_id"], "initiative_id":data["turn_id"]}
                return row.id, device.id, device.revision, json.loads(device.payload), packet, attempts


def deliver_pending(db):
    cert, key = os.environ.get("FAIRY_APNS_CERT_FILE"), os.environ.get("FAIRY_APNS_KEY_FILE")
    configured = bool(cert and Path(cert).is_file())
    claim = _claim(db, datetime.now(timezone.utc), configured=configured)
    if claim is None:
        return
    rid, did, revision, destination, packet, attempts = claim
    result = _send(cert, key, destination, packet, _id(rid + did))
    if result == "retry":
        return
    with db.tx() as s:
        device = s.get(Record, did)
        if result == "invalid" and device and device.revision == revision and json.loads(device.payload) == destination:
            s.delete(device)
        row = s.get(Record, rid)
        if row and row.status == "queued":
            data = json.loads(row.payload)
            entry = data.get("attempts", {}).get(did, {})
            if entry.get("count") == attempts:
                entry["finished"] = True
                entry["result"] = result
                _close_if_finished(row, data["attempts"], _installations(s))
                row.payload = json.dumps(data)
