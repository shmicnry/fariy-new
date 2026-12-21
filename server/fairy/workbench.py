"""Durable owner work. Only verified, replay-safe reads are reclaimed after a crash."""
import asyncio
import json
import logging
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from . import agent_context, decision, decision_read, embodiment, live_priority, method_memory, read_tools
from .service import fail
from . import web_search, agent_research, home_tasks

from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSON

from .store import Record, view

KIND = 'agent_work'
FINAL = ('cancelled', 'done', 'failed')
LIMITS = {'desktop': 1, 'web': 2, 'file': 2, 'local': 2}


def _rows():
    return select(Record).filter_by(scope='owner', kind=KIND).order_by(Record.created_at)


_STEPS = {
    "claimed": "开始核对条件", "read": "读取本机指标", "search": "检索公开来源",
    "source": "核对网页原文", "verify": "复核证据和任务版本", "done": "结果已核实",
    "yielded": "已为优先任务让路", "lease_expired": "上次执行中断", "offline": "读取未完成",
    "fallback": "改用等价读取方式", "changed": "任务或授权条件有变化",
    "no_evidence": "未找到匹配的原文", "unavailable": "读取方式暂不可用",
    "invalid_observation": "结果未通过检查", "expired": "证据已过期",
    "cancelled": "已取消", "waiting": "已暂停", "queued": "已排队",
}


def _trail(row, step):
    history = json.loads(row.payload).get('history', [])
    if not history or history[-1] != step:
        history = history[-7:] + [step]
    return dict(history=history, updated=datetime.now(UTC).isoformat())


def _update(row, status, **values):
    step = values.get("reason") or ("claimed" if status == "running" else status)
    values.update(_trail(row, step if step in _STEPS else status))
    row.revision += 1
    row.status = status
    row.payload = json.dumps({**json.loads(row.payload), **values}, ensure_ascii=False)
    return view(row)


_STATES = {
    "cancel": ("queued", "running", "waiting"),
    "hold": ("queued", "running"),
    "resume": ("waiting",),
    "move": ("queued", "waiting"),
}


def _allowed(row, revision, action):
    return row is not None and row.revision == revision and row.status in _STATES.get(action, ())


def _change(row, revision, action, when):
    if not _allowed(row, revision, action):
        raise ValueError("stale")
    if action == "cancel":
        return _update(row, "cancelled")
    if action == "hold":
        return _update(row, "waiting", reason=None)
    if action == "resume":
        return _update(row, "queued", attempts=0, reason=None)
    if when and when.tzinfo:
        return _update(row, row.status, due=when.astimezone(UTC).isoformat())
    raise ValueError("invalid")


def _publish(db, s, job, evidence, observed):
    """Commit the immutable chat result and notification event with the lease receipt."""
    if not job.get('deliver'):
        return
    delivery_id = None
    if source := job.get('source'):
        from . import card_layout, dynamic_cards
        original = view(s.get(Record, source[0]))
        card = card_layout.checked('general', job['goal'], [dict(kind='text', text=evidence)])
        message = {
            'text': '', 'hidden_roles': ['user'], 'reply': job['goal'] + '\n' + evidence,
            'session_id': original.get('session_id') or 'legacy',
            'source_ids': [source[0]], 'routing': 'local_only', 'generation': 1,
            'model_route': {'provider':'agent_delivery','cloud_used':False},
            'finished_at': observed,
        }
        if card:
            message['dynamic_card'] = dynamic_cards.projected_style(s, card)
        delivery_id = db.add(s, 'owner', 'turn', message, 'completed').id
        db.emit(s, 'owner', 'turn.completed', {'turn_id':delivery_id,'action_executed':False})
    db.emit(s, 'owner', 'agent.delivered', {'id':job['id'],'revision':job['revision']+1})
    return delivery_id


class Queue:
    def __init__(self, db):
        self.db = db

    def items(self):
        with self.db.sessions() as s:
            recent = _rows().order_by(None).order_by(Record.status.in_(FINAL), Record.created_at.desc())
            return [view(r) for r in s.scalars(recent.limit(100))]

    def transition(self, id, revision, action, when=None):
        with self.db.tx() as s:
            row = s.scalar(_rows().where(Record.id == id))
            return _change(row, revision, action, when)

    def take(self, tool, *, busy=False):
        if busy:
            return
        now = datetime.now(UTC)
        with self.db.tx() as s:
            candidates = _rows().where(Record.status.in_(('running', 'queued')))
            rows = sorted(s.scalars(candidates), key=lambda row: view(row)['due'])
            occupied = [view(r)['resource'] for r in rows if r.status == 'running']
            for row in rows:
                d = view(row)
                if row.status != 'queued' or d['tool'] != tool or datetime.fromisoformat(d['due']) > now:
                    continue
                if occupied.count(d['resource']) >= LIMITS.get(d['resource'],1):
                    continue
                return _update(row,'running',attempts=d['attempts']+1,lease=(now+timedelta(seconds=90)).isoformat())

    def note(self, job, step):
        # Keep the lease revision stable. Never persist raw observations as progress.
        if step not in ("search", "read", "source", "verify", "fallback"):
            return False
        with self.db.tx() as s:
            row = s.scalar(_rows().where(Record.id == job["id"]))
            if not self._owns(row, job):
                return False
            row.payload = json.dumps({**json.loads(row.payload), **_trail(row, step)}, ensure_ascii=False)
            return True

    @staticmethod
    def _owns(row, job):
        return (row is not None and row.status == "running" and row.revision == job["revision"]
                and datetime.fromisoformat(view(row)["lease"]) > datetime.now(UTC))

    def finish(self, job, event, evidence, *, method=None, valid=None, trial=None):
        with self.db.tx() as s:
            row = s.scalar(_rows().where(Record.id == job['id']))
            if not self._owns(row, job):
                return False
            if event == 'done' and evidence and (valid is None or valid(s)):
                observed = datetime.now(UTC).isoformat()
                current = view(row)
                delivery = _publish(self.db, s, current, evidence, observed)
                if trial and current.get("source") and current["tool"] == "measure":
                    original = s.get(Record, current["source"][0])
                    if original and original.revision == trial.revision == current["source"][1]:
                        method_memory.record(self.db, s, original, trial)
                return _update(row, 'done', result=evidence, method=method, reason=None,
                               delivery_id=delivery, observed=observed)
            if event == 'done':
                event = 'changed'
            if event in ('offline', 'yielded') and job['tool'] in ('measure', 'research') and job['attempts'] < 3:
                return _update(row,'queued', reason=event)
            return _update(row,'waiting',reason=event)

    def recover(self, now, *, replayable=('measure','research')):
        with self.db.tx() as s:
            for row in s.scalars(_rows().where(Record.status == 'running')):
                d = view(row)
                if datetime.fromisoformat(d['lease']) <= now:
                    safe = d['tool'] in replayable and d['attempts'] < 3
                    _update(row, 'queued' if safe else 'waiting', reason='lease_expired')


def _readers(service):
    return {k: t for k, t in service.read_tools.tools.items() if t.direct and t.metric}


def status_summary(service):
    """Counts only. Do not disclose task contents, subjects, or other conversations."""
    from . import home
    with service.db.sessions() as s:
        def summary(kind, states):
            counts = dict(s.execute(select(Record.status, func.count()).filter_by(scope="owner", kind=kind)
                           .where(Record.status.in_(states)).group_by(Record.status)).all())
            return "、".join(f"{name} {counts[key]}" for key, name in states.items() if key in counts) or "无待办"

        states = {"queued": "待执行", "running": "进行中", "waiting": "已暂停"}
        lines = ["本机核实任务 · " + summary(KIND, states)]
        if home.host_active(s):
            lines.append("Mac 活动 · " + summary("home_task", {
                **states, "paused": "已暂停", "awaiting_approval": "等待授权",
                "blocked": "遇到阻碍", "unknown": "结果待核对"}))
        else:
            lines.append("当前未核实 Mac 活动。")
        return "。".join(lines)


def catalog(service):
    return {
        'state': {'purpose': '核实当前任务进度、排队与停顿情况'},
        'route': {'purpose': '核对上一轮推理服务的实际调用记录'},
        'device': {'purpose': '个人健康数据由手机在本机按授权处理'},
        **{k: {'purpose': t.purpose, 'subjects': [t.label]} for k, t in _readers(service).items()},
    }


async def propose(service, turn, text, steps):
    if not steps or not read_tools.eligible(text) or not turn.get("owner_chat"):
        return
    if len(steps) == 1 and steps[0].tool in ('route', 'device', 'state'):
        return agent_context.inspect(service, turn, text, steps[0].tool)
    if (not re.search("读取|查看|查询|查查|查一下|看看|多少|剩余|测量|检测|还有|多大", text)
            or re.search("定义|举例|翻译|教程|模拟|什么意思|怎么实现|如何实现", text)):
        return
    pairs = []
    readers = _readers(service)
    for step in steps:
        tool = readers.get(step.tool)
        if not tool or tool.label not in text or step.subject != tool.label or tool in [p[0] for p in pairs]:
            return
        pairs.append((tool, tool.label))
    return await decision_read.execute(service.read_tools, service, turn, pairs, 'list', {})


async def _execute(service, queue, job):
    research = job['tool'] == 'research'
    tool = _readers(service).get(job['inputs']['name'])
    db = service.db

    def valid(s):
        row = s.get(Record, job['id'])
        if any(not service.snapshot_source_valid(s.get(Record, rid), revision, s)
               for rid, revision in job.get('basis', {}).items()):
            return False
        if source := job.get('source'):
            original = s.get(Record, source[0])
            if (not original or original.kind != 'turn' or original.status != 'completed'
                    or not service.snapshot_source_valid(original, source[1], s)
                    or job['id'] not in (view(original).get('model_route') or {}).get('work_ids', [])):
                return False
        if (not row or row.status != 'running' or row.revision != job['revision']
                or datetime.fromisoformat(job['lease']) <= datetime.now(UTC)
                or embodiment.require_active(s) != job['inputs']['epoch']):
            return False
        if research:
            return agent_research.valid(job)
        return (tool is not None and _readers(service).get(tool.key) is tool
                and decision_read.signature(tool) == job['inputs']['signature'])

    yielded = False

    def check():
        nonlocal yielded
        with db.sessions() as s:
            if not valid(s):
                return False
        yielded |= live_priority.busy(db)
        return not yielded

    def note(step):
        if not check() or not queue.note(job, step):
            raise decision.Invalidated()

    try:
        note("search" if research else "read")
        if research:
            reason, evidence = await agent_research.lookup(job['goal'], check, note)
            note('verify')
            return queue.finish(job, reason, evidence, method='公开网页原文摘录',
                                valid=lambda s: valid(s) and not live_priority.busy(db))
        with db.sessions() as s:
            ranking = method_memory.ranking(s, job['inputs']['epoch'], tool)
        choices = decision_read.ranked(tool, ranking)
        # An unavailable route is not an authorization to try an unrelated operation.
        methods = [decision_read.read_method(tool, m, tool.metric, m.key, tool.key)
                   for m in choices if m.available()]
        if not methods:
            return queue.finish(job, 'unavailable', '')
        plan = decision.Plan(methods, guard=check)
        observed = await plan.solve(tool.key)
        if plan.fallback:
            note("fallback")
        note("verify")
        if observed is None:
            return queue.finish(job, 'invalid_observation' if plan.invalid_observation else 'offline', '')
        plan.verify()
        chosen = next(m for m in choices if m.key == plan.selected[tool.key].key)
        value = tool.validate(observed, tool.metric)
        if value is None:
            return queue.finish(job, 'expired', '')
        trial = None
        if source := job.get('source'):
            by_key = {m.key: m for m in choices}
            events = [(by_key[m.key], ok, ranking.get(m.key)) for m, ok in plan.attempts]
            trial = read_tools.Trial(job['inputs']['epoch'], tool.family, events, source[1])
        return queue.finish(job, 'done', f'{value}{tool.unit}', method=chosen.label, trial=trial,
                            valid=lambda s: valid(s) and chosen.available() and not live_priority.busy(db))
    except (decision.Invalidated, HTTPException):
        return queue.finish(job, 'yielded' if yielded else 'changed', '')


async def cycle(service, active=None):
    db = service.db
    if db.standby:
        return
    q = Queue(db)
    now = datetime.now(UTC)
    data = cast(Record.payload, JSON)
    due = (Record.status == 'queued') & (data['due'].astext <= now.isoformat())
    expired = (Record.status == 'running') & (data['lease'].astext <= now.isoformat())
    with db.sessions() as s:
        if not s.scalar(_rows().where(due | expired).limit(1)):
            return
    if live_priority.busy(db):
        return
    q.recover(now)
    jobs = [job for tool, pool in [('measure','local'), ('research','web')]
            for _ in range(LIMITS[pool]) if (job := q.take(tool))]
    async def process(job):
        try:
            await _execute(service, q, job)
        except Exception as exc:
            logging.getLogger(__name__).warning('Read deferred: %s', type(exc).__name__)
            q.finish(job, 'offline', '')
    if active is None:
        await asyncio.gather(*(process(j) for j in jobs))
    else:
        for job in jobs:
            task = asyncio.create_task(process(job))
            active.add(task)
            task.add_done_callback(active.discard)


async def run(service):
    active = set()
    try:
        while True:
            await asyncio.sleep(2)
            try:
                await cycle(service, active)
            except Exception as exc:
                logging.getLogger(__name__).warning('Work queue deferred: %s', type(exc).__name__)
    finally:
        for task in active:
            task.cancel()
        await asyncio.gather(*active, return_exceptions=True)


class Work(BaseModel):
    model_config = ConfigDict(extra='forbid')
    key: UUID
    tools: list[str] = Field(default_factory=list, max_length=5)
    topics: list[str] = Field(default_factory=list, max_length=5)
    deliver: bool = Field(False, strict=True)
    when: datetime | None = None


class Control(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['hold','resume','cancel','move']
    revision: int = Field(gt=0, strict=True)
    when: datetime | None = None


def _public(task):
    public = {k: task[k] for k in ('id','goal','revision','status','attempts','due','result','method','observed','reason','deliver','resource')
            if k in task}
    if task.get("history"):
        public.update(progress=[_STEPS[k] for k in task["history"] if k in _STEPS], updated=task["updated"])
    if task["status"] == "queued" and task.get("reason"):
        public["next_step"] = "空闲时重新核实，丢弃上次未确认的结果"
    elif task["status"] == "waiting":
        public["next_step"] = {
            "changed": "请核对原任务和授权，条件已变时需重新安排",
            "no_evidence": "可换用更准确的公开关键词新建任务，或稍后继续",
        }.get(task.get("reason"), "确认条件后可继续，执行前会重新核实")
    return public


def _time(dt):
    if dt and (not dt.tzinfo or not datetime.now(UTC) < dt < datetime.now(UTC)+timedelta(days=365)):
        fail(422, 'invalid_work_time')
    return dt and dt.astimezone(UTC)


def create_batch(service, s, body, *, source=None, basis=None):
    tools = _readers(service)
    names = body.tools + body.topics
    if not 1 <= len(names) <= 5 or len(set(names)) != len(names) or not all(map(agent_research.safe, body.topics)):
        fail(422, 'invalid_work_request')
    if not set(body.tools) <= tools.keys():
        fail(422, 'invalid_work_tools')
    epoch = embodiment.require_active(s)
    prior = list(s.scalars(_rows().where(cast(Record.payload, JSON)['batch'].astext == str(body.key))))
    if prior:
        rows = list(map(view, prior))
        stamp = body.when and body.when.tzinfo and body.when.astimezone(UTC).isoformat()
        if (rows[0].get('source') != source or [r['inputs']['name'] for r in rows] != names
                or sum(r['tool']=='research' for r in rows) != len(body.topics)
                or rows[0].get('deliver', False) != body.deliver
                or (body.when and not body.when.tzinfo) or rows[0]['requested'] != stamp):
            fail(409, 'agent_key_conflict')
    else:
        if body.topics and not web_search.search_url():
            fail(409, 'public_search_unavailable')
        when = _time(body.when)
        if len(list(s.scalars(_rows().where(~Record.status.in_(FINAL)).limit(101)))) + len(names) > 100:
            fail(409, 'agent_capacity')
        rows = []
        for k in names:
            t = tools[k] if k in body.tools else None
            rows.append(view(service.db.add(s, 'owner', KIND, dict(
                goal=t.label if t else k, tool='measure' if t else 'research', batch=str(body.key),
                resource='local' if t else 'web', source=source, basis=basis or {}, deliver=body.deliver,
                inputs=dict(epoch=epoch, name=k, signature=decision_read.signature(t) if t else web_search.search_url()),
                attempts=0, requested=when and when.isoformat(), due=(when or datetime.now(UTC)).isoformat()
            ), 'queued')))
    return rows


def _home_item(task):
    # The desktop worker retains its exclusive lease, capability checks and approvals.
    status = task["status"]
    actions = {"queued":["hold","cancel"], "running":["cancel"], "paused":["resume","cancel"]}
    return dict(id=task["id"], revision=task["revision"], resource="desktop",
                goal="Mac · " + (task.get("activity") or task["kind"]),
                due=task.get("due_at") or task["created_at"],
                status={"completed":"done","paused":"waiting","blocked":"waiting",
                        "awaiting_approval":"waiting","unknown":"waiting"}.get(status,status),
                reason=status, actions=actions.get(status, []))


def _desktop(service):
    with service.db.sessions() as s:
        if not home_tasks.host_active(s):
            return []
        rows = home_tasks._tasks().where(~Record.status.in_(home_tasks.TERMINAL))
        return [_home_item(home_tasks._public(s, r)) for r in s.scalars(rows.order_by(Record.created_at).limit(100))]


def register(api, service, owner):
    q = Queue(service.db)
    path = '/agent/tasks'

    @api.get(path, dependencies=[Depends(owner)])
    def tasks(response: Response):
        response.headers['Cache-Control'] = 'no-store'
        return {'tools': [{'key': k, 'label': t.label} for k,t in _readers(service).items()],
                'search': bool(web_search.search_url()),
                'items': _desktop(service) + [_public(item) for item in q.items()]}

    @api.post(path, dependencies=[Depends(owner)])
    def submit(body: Work):
        with service.db.tx() as s:
            rows = create_batch(service, s, body)
        return {'items': list(map(_public, rows))}

    @api.post(path+'/{rid}', dependencies=[Depends(owner)])
    def control(rid: UUID, body: Control):
        with service.db.sessions() as s:
            is_home = s.scalar(home_tasks._tasks().where(Record.id == str(rid))) is not None
        if is_home:
            if body.action == "move" or body.when:
                fail(409, 'desktop_use_task_controls')
            op = "pause" if body.action == "hold" else body.action
            return _home_item(home_tasks._control(service.home, str(rid), op, body.revision))
        try:
            return _public(q.transition(str(rid), body.revision, body.action, _time(body.when)))
        except ValueError:
            fail(409,'agent_work_changed')


def receipt(items):
    return dict(provider="workbench", cloud_used=False,
                work_ids=[r["id"] for r in items], work_revisions=[r["revision"] for r in items])


def revise(service, s, change):
    previous, action, when = change
    stale = ("这组任务的状态已变化或无法核实，没有改动。请在任务中心查看。", receipt([]))
    row = s.get(Record, previous["id"])
    if not service.snapshot_source_valid(row, previous["revision"], s):
        return stale
    route = view(row).get("model_route") or {}
    ids = route.get("work_ids", [])
    revisions = route.get("work_revisions", [])
    if not ids or len(ids) != len(revisions) or route.get("provider") != "workbench":
        return stale
    rows = [s.scalar(_rows().where(Record.id == rid)) for rid in ids]
    if not all(_allowed(item, rev, action) for item, rev in zip(rows, revisions)):
        return stale
    if action == "move" and (not when or when <= datetime.now(UTC)):
        return stale
    updated = [_change(item, rev, action, when) for item, rev in zip(rows, revisions)]
    label = {"cancel":"已取消", "hold":"已暂停", "resume":"已继续"}.get(action)
    return (label or f"已改到 {when:%m月%d日 %H:%M}") + "核实任务 · " + "、".join(r["goal"] for r in updated), receipt(updated)


def _followup(service, turn, words, timezone):
    from . import chat_reminders as clock
    change = re.fullmatch(r"(?:(暂停|继续|取消)(?:刚才的|刚刚的|这组)核实任务|(?:把)?(?:刚才的|刚刚的|这组)核实任务改到(.+))", words)
    if not change:
        return
    previous = clock.previous_turn(service, turn, skip_deliveries=False)
    if not previous or not previous.get("owner_chat") or (previous.get("model_route") or {}).get("provider") != "workbench":
        return service.finish_turn(turn["id"], text="没有找到本次对话刚才的核实任务，没有改动。", metadata=receipt([]))
    action = {"取消":"cancel","暂停":"hold","继续":"resume"}.get(change[1], "move")
    due = None
    if action == "move":
        zone = clock.local_zone(timezone)
        if not zone or not clock.timing_only(change[2]):
            return service.finish_turn(turn["id"], text="新时间无法核实，没有改动。", metadata=receipt([]))
        due, gap = clock.resolve_time(change[2], datetime.now(zone))
        if gap:
            return service.finish_turn(turn["id"], text=gap, metadata=receipt([]))
    return service.finish_turn(turn["id"], agent_change=(previous, action, due), snapshot={previous["id"]: previous["revision"]})


def scheduled(service, turn, text, timezone):
    from . import chat_reminders as clock

    words = clock.POLITE.sub("", unicodedata.normalize("NFKC", text).strip(), count=1)
    if turn.get("call_only") or turn.get("media_type", "text") != "text":
        return
    if handled := _followup(service, turn, words.rstrip("。!"), timezone):
        return handled
    stamp = clock.RELATIVE.match(words) or clock.WHEN.match(words)
    if not stamp:
        return
    clause = clock.TAIL.sub("", words[stamp.end():], count=1).rstrip("。!")
    if re.search(r"翻译|不用|不想|不要|别|假设|转述|提醒|叫醒|订阅|每天|[「」“”]", clause):
        return
    delivery = re.search(r"[,、\s]*(?:并|然后)?(?:(?:用|以|做成|整理成|整理为)?卡片(?:形式)?)?(?:发给我|发我|推送给我|告诉我)$", clause)
    if delivery:
        clause = clause[:delivery.start()]
    public = re.fullmatch(r"(?:请|帮我)?(?:联网|上网|公开)(?:查一下|查查|查询|搜索|查|搜)\s*(.+)", clause)
    topics, basis = [], {}
    again = re.fullmatch(r"(?:请|帮我)?(?:重新|再)(?:联网)?(?:查|搜|查询|搜索)(?:一下|一次|一遍)", clause)
    if public or again:
        if again:
            from .continuity import referent
            prior, basis = referent(service, turn) or ({}, {})
            route = prior.get('model_route') or {}
            if (route.get('provider') != 'searxng' or route.get('price_query')
                    or route.get('query_day') or route.get('needs_date')):
                return service.finish_turn(turn["id"], text="未安排。请确认这次要定时查询的公开关键词。", metadata=receipt([]))
            topic = route.get('public_terms') or ''
        else:
            topic = public[1].strip()
        if not agent_research.safe(topic) or not web_search.search_url():
            return service.finish_turn(turn["id"], text="未安排。请在任务中心确认公开关键词和搜索服务。", metadata=receipt([]))
        topics.append(topic)
    readers = _readers(service)
    pairs = decision_read.bind(service.read_tools, clause)
    names = [t.key for t in readers.values() if t.subject(clause)]
    if pairs and pairs[1] == "list":
        names = [t.key for t, _ in pairs[0] if t.key in readers]
        if len(names) != len(pairs[0]):
            names = []
    elif len(names) != 1:
        names = []
    if topics:
        names = []
    if not names and not topics:
        if delivery or re.search("发我|发给我|推送", clause) or ("告诉我" in clause and re.search("查|更新|最新|实时|追踪", clause)):
            return service.finish_turn(turn["id"], text="尚未安排自动查询和投递，当前没有能核实这项任务的执行回执。",
                                       metadata={"provider":"workbench","cloud_used":False})
        return
    zone = clock.local_zone(timezone)
    if zone is None:
        return
    due, gap = clock.resolve_time(stamp[0], datetime.now(zone))
    if gap or due <= datetime.now(zone) or due >= datetime.now(zone) + timedelta(days=365):
        return service.finish_turn(turn["id"], text=gap or "未安排任务，请选择未来一年内的时间。", metadata=receipt([]))
    work = Work(key=turn["id"], tools=names, when=due, topics=topics, deliver=bool(delivery))
    return service.finish_turn(turn["id"], agent_work=work, snapshot=basis)
