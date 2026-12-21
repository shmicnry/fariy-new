"""Bind local observations by the runtime catalog, never by a list of applications."""
import re
from decimal import Decimal

from . import continuity, decision, embodiment, method_memory
from .call_intents import call_phrase
from .expression import Gap
from .store import Record, view


# Operations describe relations between facts. No domain labels or input values.
_OPERATIONS = {
    "difference": r"相差(?:多少)?|差多少|差值(?:是多少)?|差额",
    "sum": r"合计(?:多少)?|加起来(?:是多少|多少)?|总和(?:是多少)?|一共多少",
    "ratio": r"前者占后者(?:的百分比|多少|的比例)?|占比(?:多少)?",
    "compare": r"哪个(?:更|比较)?(?:大|高|多)|比较一下|对比一下",
}
_VERB = re.compile(r"(?:请|麻烦)?(?:帮我|给我)?(?:同时|分别)?(?:查一下|查查|查询|查看|看看|读取|告诉我|比较|对比)")
_JOIN = re.compile(r"以及|还有|、|和|与|及|,")


def operation(text):
    return next((name for name, pattern in _OPERATIONS.items()
                 if re.fullmatch(r"(?:那|再|算一下|算算|计算)?(?:" + pattern + r")(?:呢|吧)?", text)), None)


def bind(registry, phrase):
    """Require complete clause coverage. Partial matches never authorize a subset."""
    prefix = _VERB.match(phrase)
    if not prefix:
        return
    body = phrase[prefix.end():]
    body, sep, tail = body.rpartition(",")
    op = operation(tail) if sep else None
    if not op:
        body = phrase[prefix.end():]
        op = "compare" if prefix[0].endswith(("比较", "对比")) else "list"
    local = any(t.label in body for t in registry.tools.values())
    labels = _JOIN.split(body)
    if not 2 <= len(labels) <= 4 or any(not item for item in labels):
        return [] if local and len(labels) > 1 else None
    chosen = []
    shared = ""
    for label in labels:
        candidates = []
        for tool in registry.tools.values():
            for candidate in (label, prefix[0] + label, shared + label, "读取" + label):
                subject = tool.subject(candidate)
                if subject:
                    candidates.append((tool, subject))
                    break
        if len(candidates) != 1 or not candidates[0][0].direct:
            return [] if local or chosen or candidates else None
        if not chosen:
            shared = (prefix[0] + label).partition(candidates[0][1])[0]
        chosen.append(candidates[0])
    if len(set(t.key for t, _ in chosen)) != len(chosen):
        return []
    return chosen, op


def compute(op, pairs, values):
    unit = pairs[0][0].unit
    numbers = [Decimal(str(v)) for v in values]
    if op == "compare":
        labels = [tool.label for (tool, _), number in zip(pairs, numbers) if number == max(numbers)]
        return "各项相同。" if len(labels) == len(numbers) else "最高的是" + "、".join(labels) + "。"
    if op == "ratio":
        if not numbers[1]:
            return None
        name, result, unit = "占比", numbers[0] / numbers[1] * 100, "%"
    elif op == "sum":
        name, result = "合计", sum(numbers)
    else:
        name, result = "相差", abs(numbers[0] - numbers[1])
    display = format(result, ".4f").rstrip("0").rstrip(".")
    if result != 0 and Decimal(display) == 0:
        display = format(result.normalize(), ".3E")
    return f"{name} {display}{unit}。"


async def resume(registry, service, turn, *, recheck=False, previous=None):
    from .read_tools import eligible

    op = None if recheck else operation(call_phrase(turn["text"]))
    if not recheck and not op:
        return
    previous = previous or continuity.referent(service, turn)
    if not previous:
        return
    data, refs = previous
    route = data.get("model_route") or {}
    binding = route.get("binding")
    if (route.get("provider") != "verified_tools" or not binding or route.get("review_level")
            or (not recheck and len(binding) < 2)):
        return
    pairs = []
    for key, subject, versions in binding:
        t = registry.tools.get(key)
        if not t or not t.direct or versions != signature(t):
            return unavailable(service, turn)
        pairs.append((t, subject))
    if eligible(turn["text"]):
        return await execute(registry, service, turn, pairs, op or route["operation"], refs,
                             prior_epoch=route["read_epoch"], recheck=recheck)


def signature(tool):
    return [tool.family, tool.metric, tool.unit, *[m.key + ":" + m.version for m in tool.methods]]


def unavailable(service, turn, subject="要查询的本机项目"):
    return service.finish_turn(turn["id"], text=Gap("unverified", subject),
                               metadata={"provider":"verified_tools", "cloud_used":False,
                                         "decision":decision.receipt("read", "blocked", ["check"])})


def ranked(tool, rank):
    methods = [m for m in tool.methods if m.key not in rank or not rank[m.key].paused]
    return sorted(methods, key=lambda m: rank[m.key].score if m.key in rank else 0, reverse=True)


def read_method(tool, method, metric, key, goal):
    async def read(_):
        return await method.read(metric)
    return decision.Method(key, goal, (), read, method.available,
                           lambda value: tool.validate(value, metric) is not None)


async def execute(registry, service, turn, pairs, op, refs, *, prior_epoch=None, recheck=False):
    from .read_tools import Trial
    if op != "list" and len({t.unit for t, _ in pairs}) != 1:
        return unavailable(service, turn, "不同单位之间的计算")
    if op in ("ratio", "difference") and len(pairs) != 2:
        return unavailable(service, turn, "需要两项读数的计算")
    if not all(any(m.available() for m in t.methods) for t, _ in pairs):
        return unavailable(service, turn)

    def current():
        with service.db.sessions() as s:
            row = s.get(Record, turn["id"])
            if (not row or row.status != "pending" or row.revision != turn["revision"]
                    or not service.turn_source_visible(s, row) or view(row)["text"] != turn["text"]
                    or any(registry.tools.get(t.key) is not t for t, _ in pairs)
                    or not all(service.snapshot_source_valid(s.get(Record, k), rev, s) for k, rev in refs.items())):
                return
            return embodiment.require_active(s)

    epoch = current()
    if epoch is None or prior_epoch is not None and epoch != prior_epoch:
        return service.finish_turn(turn["id"], error="context_snapshot_invalidated")
    with service.db.sessions() as s:
        ranks = {t.family: method_memory.ranking(s, epoch, t) for t, _ in pairs}

    methods, sources, goals, readings = [], {}, [], {}
    learned = False
    for t, subject in pairs:
        rank = ranks[t.family]
        order = ranked(t, rank)
        learned |= order != list(t.methods)
        metric = t.metric or subject
        probes = []
        for m in order:
            key = t.key + "/" + m.key
            sources[key] = (t, m)
            dest = key if recheck else t.key
            methods.append(read_method(t, m, metric, key, dest))
            probes.append(dest)
        goals.append((t, metric, probes if recheck else probes[:1]))

    if not methods:
        return unavailable(service, turn, "已短暂停用的本机读数")
    derive = op != "list" and not recheck and all(probes for _, _, probes in goals)
    if derive:
        async def calculate(inputs):
            return compute(op, pairs, [t.validate(inputs[t.key], metric) for t, metric, _ in goals])
        methods.append(decision.Method("@compute", "@result", tuple(t.key for t, _ in pairs), calculate))
    plan = decision.Plan(methods, guard=lambda: current() == epoch)
    disagreement = matched = False
    try:
        if not recheck and len(goals) > 1 and all(probes for _, _, probes in goals):
            await plan.solve_many([t.key for t, _, _ in goals])
        computed = await plan.solve("@result") if derive else None
        for t, metric, probes in goals:
            facts = {}
            for probe in probes:
                value = await plan.solve(probe)
                if value is not None:
                    facts[probe] = t.validate(value, metric)
            if decision.conflict(facts):
                disagreement = True
            elif facts:
                readings[t.key] = next(iter(facts.values()))
                matched |= len(facts) > 1
        plan.verify()
    except decision.Invalidated:
        if current() != epoch:
            return service.finish_turn(turn["id"], error="context_snapshot_invalidated")
        return unavailable(service, turn)

    route = dict(provider="verified_tools", cloud_used=False, tools=[t.key for t, _ in pairs],
                 read_epoch=epoch, operation=op, read_attempts=sum(m.key in sources for m, _ in plan.attempts))
    if not turn.get("call_only") and all(t.direct for t, _ in pairs):
        route["binding"] = [[t.key, subject, signature(t)] for t, subject in pairs]
    if recheck:
        route["review_level"] = "recheck"
    steps = ["check", "read", "verify"]
    complete = len(readings) == len(pairs)
    if disagreement:
        route["comparison"] = "disputed"
        reply = Gap("unverified", "本次结果", reason="两次读数不一致")
        state = "disputed"
    elif not readings:
        reply = Gap("unverified", "本次读数")
        state = "blocked"
    else:
        if matched:
            route["comparison"] = "matched"
        lines = [f"{t.label}为 {readings[t.key]}{t.unit}。" if t.key in readings
                 else f"{t.label}未核实。" for t, _ in pairs]
        if complete and op != "list":
            if recheck:
                computed = compute(op, pairs, list(readings.values()))
            complete = computed is not None
            lines.append(computed or "分母为零，无法计算占比。")
            steps.append("compute")
        reply = "\n".join(lines)
        state = "verified" if complete else "partial"
    route["decision"] = decision.receipt("compare" if op != "list" else "read", state, steps,
        fallback=plan.fallback, learned=learned, continued=prior_epoch is not None)

    # One observation per turn and method. Multiple metrics are not independent votes.
    grouped = {}
    for method, ok in plan.attempts:
        if method.key not in sources:
            continue
        t, m = sources[method.key]
        entry = grouped.setdefault(t.family, {}).setdefault(m.key, [m, True, ranks[t.family].get(m.key)])
        entry[1] &= ok
    trials = [Trial(epoch, family, list(events.values()), turn["revision"]) for family, events in grouped.items()
              if not disagreement]
    batch = Trial(epoch, "", [], turn["revision"], tuple(trials))
    return service.finish_turn(turn["id"], text=reply, snapshot=refs, metadata=route, method_trial=batch)
