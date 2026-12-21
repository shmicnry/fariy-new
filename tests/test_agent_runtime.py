import asyncio
from uuid import uuid4

from tests.test_p1 import factory, local
from tests.test_v18_cognition import send
from tests.test_v36_decision import pair

ROOT = '/v2/agent/tasks'


def test_previous_invocation_is_observed_not_guessed(factory):
    _, c = factory(lambda _: local('所有回答都是云端'))
    send(c, '给我一句问候')
    r = send(c,'你现在有用到后台的模型吗')
    assert 'fixture' in r['reply'] and '本地' in r['reply']
    assert 'fixture' in send(c,'云端？用的哪个模型')['reply']
    assert 'fixture' not in send(c,'刚才用的是哪个模型',sid=c.post("/v2/sessions",json={}).json()["session_id"])['reply']


def test_health_boundary_does_not_invent_missing_records(factory):
    _, c = factory(lambda _: local('没有接入任何健康设备'))
    for q in ('我身体状况咋样','你不是可以访问我的健康数据吗'):
        r = send(c,q)
        assert 'iPhone' in r['reply'] and '健康分析' in r['reply']


def test_controls_require_revision_and_key(owner_app):
    app, c = owner_app
    response = c.get(ROOT)
    assert response.status_code == 200
    tool = response.json()['tools'][0]
    key = str(uuid4())
    payload = {'key':key, 'tools':[tool['key']]}
    one = c.post(ROOT,json=payload).json()['items'][0]
    assert c.post(ROOT,json=payload).json()['items'][0]['id'] == one['id']
    assert c.post(ROOT,json=dict(payload,tools=['invalid'])).status_code == 422
    action = ROOT+'/'+one['id']
    assert c.post(action,json={'action':'hold','revision':1}).json()['status']=='waiting'
    assert c.post(action,json={'action':'resume','revision':1}).status_code==409
    assert c.post(action,json={'action':'resume','revision':2}).json()['status']=='queued'
    assert c.post(action,json={'action':'cancel','revision':3}).json()['status']=='cancelled'
    c.headers.clear()
    assert c.get(ROOT).status_code in (401,403)


def test_new_readers_fallback_and_concurrency(owner_app):
    app,c=owner_app
    words,calls,values=pair(app)
    response=c.get(ROOT)
    assert response.status_code==200
    keys=[t['key'] for t in response.json()['tools'] if t['label'] in words]
    assert len(keys)==2
    r=c.post(ROOT,json={'key':str(uuid4()),'tools':keys}).json()
    assert len(r['items'])==2
    from fairy.workbench import cycle
    asyncio.run(cycle(app.state.service))
    results=c.get(ROOT).json()['items']
    assert all(x['status']=='done' and x['method']=='读数乙' for x in results)
    assert set(x['result'] for x in results)=={'42m','10m'}
    assert len(calls)==4
    c.post(ROOT,json={'key':str(uuid4()),'tools':keys})
    values['allowed']=False
    asyncio.run(cycle(app.state.service))
    assert len(calls)==4
    assert [r['status'] for r in c.get(ROOT).json()['items'][:2]]==['waiting','waiting']


def test_late_result_cannot_overwrite_cancelled_task(owner_app):
    from fairy.workbench import Queue
    db=owner_app[0].state.db
    q=Queue(db)
    c = owner_app[1]
    tool = c.get(ROOT).json()['tools'][0]
    row = c.post(ROOT,json={'key':str(uuid4()),'tools':[tool['key']]}).json()['items'][0]
    job=q.take('measure')
    q.transition(row['id'],job['revision'],'cancel')
    assert not q.finish(job,'done','old')
    assert q.items()[0]['status']=='cancelled'


def test_match_requires_fresh_frame_and_does_not_post_inputs():
    from fairy import software_engine
    class Surface:
        def observe(self):
            return dict(window='A',nodes=[],truncated=False)
        def match_visible(self,window,query):
            assert window=='A'
            return query==target
    target = 'Sample'+uuid4().hex[:6]
    proof=software_engine.solve(Surface(),'find',target,lambda:None)
    assert proof['proof']=='found' and not proof['route']


def test_share_intent_accepts_learning_only_from_the_owner():
    from fairy.chat_douyin import request
    from tests.test_chat_douyin import SHARE
    assert request(SHARE+'这个抖音视频你可以学一下提升下自己')
    assert not request(SHARE+'这条不要学')
    assert not request(SHARE+'研究一下然后帮我购买')


def test_schedule_bound_to_registered_methods_and_actual_receipt(owner_app):
    app,c=owner_app
    words, _, _ = pair(app)
    result=send(c,'明天上午9点25，'+words)
    assert '任务中心' in result['reply'] and '09:25' in result['reply']
    tasks = c.get(ROOT).json()['items']
    assert len(tasks)==2
    assert all(r['status']=='queued' and r['goal'] in words for r in tasks)
    assert len(result['model_route']['work_ids'])==2
    from fairy.workbench import cycle
    asyncio.run(cycle(app.state.service))
    assert c.get(ROOT).json()['items']==tasks
    send(c,'不要明天上午9点25，'+words)
    assert c.get(ROOT).json()['items']==tasks


def test_cannot_promise_unavailable_future_execution(factory):
    app,c=factory(lambda _: local('我明天会发给你'))
    result=send(c,'明天9:25，对上面这些信息查最新结果发我')
    assert '未安排' in result['reply'] and not c.get(ROOT).json()['items']


def test_concurrent_goals_share_dependency():
    from fairy.decision import Method,Plan
    marks=[]
    gate=asyncio.Event()

    async def dep(_):
        marks.append('shared')
        return 2

    async def independent(values):
        marks.append('running')
        if len(marks)==3:
            gate.set()
        await asyncio.wait_for(gate.wait(),.5)
        return values['shared']*2

    plan=Plan([Method('base','shared',(),dep)]+[Method(k,k,('shared',),independent) for k in ['a','b']])
    assert asyncio.run(plan.solve_many(['a','b']))==[4,4]
    assert marks.count('shared')==1


def test_read_only_queue_never_replays_unknown_effects(owner_app):
    from datetime import UTC, datetime, timedelta
    from fairy.workbench import Queue
    q = Queue(owner_app[0].state.db)
    from fairy.workbench import KIND
    with q.db.tx() as s:
        q.db.add(s, 'owner', KIND, dict(tool='unknown', resource='desktop', attempts=0,
                 due=datetime.now(UTC).isoformat()), 'queued')
    job = q.take('unknown')
    q.recover(datetime.now(UTC)+timedelta(minutes=2))
    assert q.items()[0]['status'] == 'waiting'
    assert not q.take('unknown')
    assert not q.finish(job, 'done', 'old')


def test_scheduled_source_and_revision_required(owner_app):
    import json
    from fairy.store import Record
    from fairy.workbench import cycle
    app, c = owner_app
    words, calls, _ = pair(app)
    turn = send(c,'明天上午9点25，'+words)
    with app.state.db.tx() as s:
        row = s.get(Record, turn['id'])
        row.payload = json.dumps({**json.loads(row.payload), 'hidden_roles':['user']})
        for rid in turn['model_route']['work_ids']:
            row = s.get(Record, rid)
            row.payload = json.dumps({**json.loads(row.payload), 'due':'2020-01-01T00:00:00+00:00'})
    asyncio.run(cycle(app.state.service))
    assert not calls
    assert all(i['status']=='waiting' for i in c.get(ROOT).json()['items'])


def test_model_topic_is_not_necessarily_an_inspection(factory):
    _,c = factory(lambda _: local('示例内容'))
    send(c,'给我一句问候')
    r = send(c,'你能教我搭建模型吗')
    assert (r.get('model_route') or {}).get('provider') != 'self_inspection'


def test_unavailable_delivery_does_not_schedule_partial_read(factory):
    app,c = factory(lambda _:local('我明天会发给你'))
    r = send(c, '明天9:25，把它们的对照表发我')
    assert '未安排' in r['reply'] and not c.get(ROOT).json()['items']


def test_chat_task_revision_is_atomic_and_no_cross_session(owner_app):
    app,c=owner_app
    words, _, _ = pair(app)
    send(c,'明天上午9点25，'+words)
    rows = c.get(ROOT).json()['items']
    other = c.post('/v2/sessions',json={}).json()['session_id']
    send(c,'取消刚才的核实任务',sid=other)
    assert rows == c.get(ROOT).json()['items']
    moved = send(c,'把刚才的核实任务改到明天上午十点')
    assert '10:00' in moved['reply']
    after = c.get(ROOT).json()['items']
    assert all(i['revision']==2 for i in after)
    assert {i['id'] for i in rows} == {i['id'] for i in after}
    send(c,'暂停刚才的核实任务')
    assert all(i['status']=='waiting' for i in c.get(ROOT).json()['items'])
    send(c,'继续刚才的核实任务')
    assert all(i['status']=='queued' for i in c.get(ROOT).json()['items'])
    assert '已取消' in send(c,'取消刚才的核实任务')['reply']
    assert all(i['status']=='cancelled' for i in c.get(ROOT).json()['items'])


def test_one_changed_item_invalidates_the_batch(owner_app):
    app,c=owner_app
    words, _, _ = pair(app)
    send(c,'明天上午9点25，'+words)
    one = c.get(ROOT).json()['items'][0]
    c.post(ROOT+'/'+one['id'],json={'action':'hold','revision':1})
    reply = send(c,'取消刚才的核实任务')
    assert '没有改动' in reply['reply']
    assert {i['status'] for i in c.get(ROOT).json()['items']} == {'queued','waiting'}


def test_state_is_read_from_queue_not_model(factory):
    app,c = factory(lambda _:local('没有任务'))
    words, _, _ = pair(app)
    send(c,'明天上午9点25，'+words)
    one = c.get(ROOT).json()['items'][0]
    c.post(ROOT+'/'+one['id'],json={'action':'hold','revision':1})
    r = send(c,'还有什么事卡着没做完')
    assert '待执行 1' in r['reply'] and '已暂停 1' in r['reply']
    assert r['model_route']['provider']=='self_inspection'
    assert len(c.get(ROOT).json()['items'])==2


def test_live_job_is_not_hidden_by_completed_history(owner_app):
    from fairy.workbench import Queue, KIND
    app, c = owner_app
    q = Queue(app.state.db)
    tool = c.get(ROOT).json()['tools'][0]
    row = c.post(ROOT,json={'key':str(uuid4()),'tools':[tool['key']]}).json()['items'][0]
    with app.state.db.tx() as s:
        for _ in range(102):
            app.state.db.add(s, 'owner', KIND, {}, 'done')
    assert q.items()[0]['id']==row['id']


def test_expired_measurement_and_preempted_read_cannot_commit(owner_app, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from fairy.workbench import Queue, cycle
    from fairy import live_priority
    app,c = owner_app
    q = Queue(app.state.db)
    tool = c.get(ROOT).json()['tools'][0]
    c.post(ROOT,json={'key':str(uuid4()),'tools':[tool['key']]})
    monkeypatch.setattr(live_priority,'busy',lambda db: True)
    asyncio.run(cycle(app.state.service))
    assert q.items()[0]['attempts']==0
    job = q.take('measure')
    monkeypatch.setattr('fairy.workbench.datetime', type('Later',(datetime,),{
        'now': staticmethod(lambda tz: datetime.now(UTC)+timedelta(minutes=5))}))
    assert not q.finish(job, 'done', 'late')
    q.recover(datetime.now(UTC)+timedelta(minutes=6))
    assert q.items()[0]['status']=='queued'


def test_model_proposal_requires_a_real_read_request(factory):
    from fairy import workbench, read_tools
    app,_=factory(lambda _:local('ok'))
    _,calls,_ = pair(app)
    t = next(t for t in app.state.read_tools.tools.values() if t.family=='new_family')
    step = read_tools.Step(tool=t.key,subject=t.label)
    assert not asyncio.run(workbench.propose(app.state.service,{'owner_chat':True},
                           '如何定义'+t.label,[step]))
    assert not calls


def test_distributive_language_and_negative_instructions_are_distinct():
    from fairy.read_tools import eligible
    assert eligible("两项读数现在分别有多少")
    assert eligible("分别查一下这两个读数")
    for phrase in ("别查这两项", "分别别查这两项", "这部分别查", "请分别查，但别发送",
                   "请不要分别查询", "这部分别帮我查", "分别查询，第二个不用查"):
        assert not eligible(phrase)


def test_local_proposal_uses_live_catalog_and_reads_both_sources(factory):
    from tests.test_language_tools import plan
    chosen = []

    def handler(request):
        assert chosen and all(s['tool'] in request.content.decode() for s in chosen)
        return plan(chosen,reply="未核实的猜测")

    app,c = factory(handler)
    words,calls,_ = pair(app)
    chosen.extend({'tool': t.key, 'subject': t.label}
                  for t in app.state.read_tools.tools.values() if t.family=='new_family')
    reply = send(c,words[2:]+'，现在分别有多少')
    assert reply['model_route']['provider']=='verified_tools'
    assert len(calls)==4 and '42m' in reply['reply'] and '10m' in reply['reply']
    assert '猜测' not in reply['reply']
    assert 'fixture' in send(c,'刚才用的是哪个模型')['reply']
