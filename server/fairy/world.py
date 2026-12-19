"""One current view of owner-attributed claims for chat, review and autonomous study."""
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
import json
import re
import unicodedata

from .seeds import source_clusters
from .store import view


def clock():
    return datetime.now(timezone.utc)


def qualifiers(instance, valid_from, valid_to, basis):
    """Normalize half-open intervals, preserving the original replay key for old callers."""
    options = {}
    if instance is not None:
        if not instance.strip():
            raise ValueError()
        options["instance"] = instance.strip()
    if basis not in ("observation", "statement", "inference", "prediction"):
        raise ValueError()
    if basis != "statement":
        options["basis"] = basis
    for key, value in (("valid_from", valid_from), ("valid_to", valid_to)):
        if value is not None:
            stamp = datetime.fromisoformat(value)
            if not stamp.tzinfo:
                raise ValueError()
            options[key] = stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")
    if valid_from and valid_to and options["valid_from"] >= options["valid_to"]:
        raise ValueError()
    if basis == "observation" and valid_from and datetime.fromisoformat(valid_from) > clock():
        raise ValueError()
    return options


# Explicit dimensions only. Never infer a unit for a serial number or bare figure.
_UNITS = {
    alias: (dimension, shift)
    for dimension, units in {
        "volume": {0: "L l 升 公升", -3: "mL ml 毫升", -6: "μL μl 微升"},
        "mass": {0: "g 克", 3: "kg 千克 公斤", -3: "mg 毫克"},
        "length": {0: "m 米", 3: "km 千米 公里", -2: "cm 厘米", -3: "mm 毫米"},
    }.items() for shift, names in units.items() for alias in names.split()
}


def comparable(raw):
    text = unicodedata.normalize("NFKC", raw).strip()
    match = re.fullmatch(r"([+-]?\d{1,15}(?:\.\d{1,10})?)\s*(\w{1,4})", text)
    if match and match[2] in _UNITS:
        dimension, shift = _UNITS[match[2]]
        return dimension, Decimal(match[1]).scaleb(shift)
    return raw.strip()


def scope(item):
    return item["subject"].strip(), item.get("instance"), item["predicate"].strip()


def _time(item, field):
    raw = item.get(field)
    return datetime.fromisoformat(raw) if raw else None


def _assess(group, sources, at):
    values = {c["id"]: comparable(c["value"]) for c in group}
    origins = {c["id"]: sources[c["source_ids"][0]][1] for c in group if c["source_eligible"]}
    reports = defaultdict(list)
    observers = []
    for item in group:
        start, end = _time(item, "valid_from"), _time(item, "valid_to")
        if not item["source_eligible"]:
            item["assessment"] = "unavailable"
            continue
        if item["basis"] == "observation":
            observed = start or _time(item, "created_at")
            if observed <= at and (not end or observed < end):
                observers.append((observed, item))
        if start and start > at:
            item["assessment"] = "future"
        elif end and end <= at:
            item["assessment"] = "past"
        elif item["basis"] in ("prediction", "inference"):
            item["assessment"] = "prediction" if item["basis"] == "prediction" else "hypothesis"
        else:
            reports[values[item["id"]]].append(item)
    for value, agreeing in reports.items():
        other = [item["id"] for key, items in reports.items() if key != value for item in items]
        distinct = len({origins[c["id"]] for c in agreeing})
        for item in agreeing:
            item.update(independent_sources=distinct, conflicts_with=other,
                        assessment="disputed" if other else "corroborated" if distinct > 1 else "reported")
    # Later, independent observations only. Keep checking historical forecasts after expiry.
    for item in group:
        if item["basis"] != "prediction" or not item["source_eligible"]:
            continue
        created = _time(item, "created_at")
        start, end = _time(item, "valid_from"), _time(item, "valid_to")
        outcomes = {
            values[obs["id"]] == values[item["id"]] for observed, obs in observers
            if observed > created and _time(obs, "created_at") > created
            and (not start or start <= observed) and (not end or observed < end)
            and origins[obs["id"]] != origins[item["id"]]
        }
        item["prediction_result"] = ("contested" if len(outcomes) == 2 else "supported" if True in outcomes
                                     else "refuted" if False in outcomes else "pending")


def assess_observations(items, sources, at):
    """Assess a bounded snapshot without admitting it to long-term memory."""
    groups = defaultdict(list)
    for item in items:
        groups[scope(item)].append(item)
    for group in groups.values():
        _assess(group, sources, at)
    return items


def project(session, service):
    claims = [view(row) for row in service.rows(session, "world_claim") if row.status == "active"]
    if not claims:
        return []
    hidden = {key for row in service.rows(session, "memory_policy")
              for key in json.loads(row.payload).get("suppressed_source_ids", [])}
    refs = {c["source_ids"][0] for c in claims} - hidden
    sources = source_clusters(session, service, refs)
    for item in claims:
        item.setdefault("basis", "statement")
        key = item["source_ids"][0]
        data, _, revision = sources.get(key, ({}, None, None))
        item.update(source_eligible=key in sources, source_revision=revision,
                    source_quality=data.get("quality", {"rating": "unreviewed"}),
                    conflicts_with=[], independent_sources=0, prediction_result=None)
    return assess_observations(claims, sources, clock())


def conflicts(session, service):
    groups = defaultdict(list)
    for row in project(session, service):
        if row["assessment"] == "disputed":
            groups[scope(row)].append(row)
    for group in groups.values():
        if len({row["source_ids"][0] for row in group}) > 1:
            rows = sorted(group, key=lambda row: row["id"])
            version = ":".join(f"{r['id']}@{r['source_revision']}" for r in rows)
            yield "conflict:" + version, [r["id"] for r in rows], rows[0]


_INACTIVE = {"past", "future", "unavailable"}


def recall(session, service, query, context, snapshot):
    groups = defaultdict(list)
    for item in project(session, service):
        if item["assessment"] not in _INACTIVE:
            groups[scope(item)].append(item)
    instances = defaultdict(set)
    fields = defaultdict(set)
    for name, instance, predicate in groups:
        if instance and instance in query:
            instances[name].add(instance)
        if predicate in query:
            fields[name].add(predicate)
    for (name, instance, predicate), claims in groups.items():
        if name not in query or (instances[name] and instance not in instances[name]):
            continue
        if fields[name] and predicate not in fields[name]:
            continue
        seen = set()
        for item in claims:
            if len(context["entries"]) >= 20:
                return
            snapshot[item["id"]] = item["revision"]
            snapshot[item["source_ids"][0]] = item["source_revision"]
            if instance and not instances[name]:
                context["entries"].append(dict(kind="world_claim", subject=name, predicate=predicate,
                                               assessment="ambiguous", source_ids=item["source_ids"]))
                break
            key = item["basis"], comparable(item["value"])
            if key not in seen:
                seen.add(key)
                context["entries"].append({k: item[k] for k in (
                    "kind", "subject", "predicate", "instance", "value", "quote", "verification", "basis",
                    "source_quality", "conflicts_with", "source_ids", "valid_from", "valid_to", "assessment",
                    "independent_sources", "prediction_result") if k in item})


def recheck(session, service, ids, snapshot, query):
    """A new claim can contradict the selected record without revising that record."""
    rows = project(session, service)
    selected = [item for item in rows if item["id"] in ids]
    if len(selected) != len(ids) or any(c["assessment"] in _INACTIVE for c in selected):
        return "expired"
    if any(c.get("instance") and c["instance"] not in query for c in selected):
        return "ambiguous"
    disputed = [c for c in selected if c["assessment"] == "disputed"]
    if disputed:
        conflicts = {i for c in disputed for i in c["conflicts_with"]}
        for row in rows:
            if row["id"] in conflicts:
                snapshot[row["id"]] = row["revision"]
                snapshot[row["source_ids"][0]] = row["source_revision"]
        return "disputed"
    pending = {scope(c) for c in selected if c["basis"] in ("prediction", "inference")}
    if pending and any(scope(c) in pending and c["assessment"] not in _INACTIVE
                       and c["id"] not in ids and c["basis"] == "observation" for c in rows):
        return "changed"
