import asyncio
import json
from uuid import uuid4

from sqlalchemy import select

from fairy import workbench, web_search, chat_search
from fairy.store import Record, Event, view
from tests.test_v18_cognition import send

ROOT = '/v2/agent/tasks'


def setup_search(monkeypatch, term):
    calls = []
    async def search(query, **kw):
        calls.append(query)
        return {'results':[{'url':'https://example.org/page'}, {'url':'https://example.net/article'}]}
    async def source(hit):
        return None if 'org' in hit['url'] else '研究资料 ' + term + ' 新的公开记录'
    monkeypatch.setattr(web_search,'search_url',lambda:'http://127.0.0.1:9012/search')
    monkeypatch.setattr(web_search,'search',search)
    monkeypatch.setattr(chat_search,'source_text',source)
    return calls


def test_public_delivery(owner_app, monkeypatch):
    app,c=owner_app
    calls=setup_search(monkeypatch,'太阳风')
    result=send(c,'明天上午9点25，联网查太阳风，发给我')
    assert result['model_route']['work_ids']
    job=c.get(ROOT).json()['items'][0]
    assert job['deliver'] and job['goal']=='太阳风'
    with app.state.db.tx() as s:
        row=s.get(Record,job['id'])
        row.payload=json.dumps({**json.loads(row.payload),'due':'2020-01-01T00:00:00+00:00'})
    for _ in range(2):
        asyncio.run(workbench.cycle(app.state.service))
    assert calls==['太阳风']
    history=c.get('/v2/sessions/legacy/messages').raise_for_status().json()
    assert history[-1]['dynamic_card']['title']=='太阳风' and history[-1]['role']=='assistant'
    with app.state.db.sessions() as s:
        row=view(s.get(Record,job['id']))
        turn=view(s.get(Record,row['delivery_id']))
        assert turn['dynamic_card']['title']=='太阳风'
        assert turn['source_ids']==[result['id']] and 'example.net' in turn['reply']
        assert len(list(s.scalars(select(Event).filter_by(type='agent.delivered'))))==1


def test_private_and_ambiguous(owner_app,monkeypatch):
    app,c=owner_app
    calls=setup_search(monkeypatch,'太阳风')
    for text in ['我的密码','上面这些','https://example.org','文件附件','发给别人','']:
        assert c.post(ROOT,json={'key':str(uuid4()),'topics':[text]}).status_code==422
    assert not calls


def test_replay_and_revocation(owner_app,monkeypatch):
    app,c=owner_app
    calls=setup_search(monkeypatch,'太阳风')
    post={'key':str(uuid4()),'topics':['太阳风'],'deliver':True}
    assert c.post(ROOT,json=post).status_code==200
    assert c.post(ROOT,json=dict(post,deliver=False)).status_code==409
    monkeypatch.setattr(web_search,'search_url',lambda:None)
    asyncio.run(workbench.cycle(app.state.service))
    assert not calls and c.get(ROOT).json()['items'][0]['status']=='waiting'


def test_private_notification_retry_is_not_chat_replay(owner_app,monkeypatch):
    from fairy import initiative_push as push, initiative
    app,c=owner_app
    db=app.state.db
    setup_search(monkeypatch,'星际尘埃')
    push.register(db,str(uuid4()),'sandbox','fake',scheduled={})
    monkeypatch.setattr(initiative,'_pause_reason',lambda *args,**kw:None)
    body={'key':str(uuid4()),'topics':['星际尘埃'],'deliver':True}
    [job]=c.post(ROOT,json=body).raise_for_status().json()['items']
    asyncio.run(workbench.cycle(app.state.service))
    calls=[]
    def mock_send(cert,key,target,packet,rid):
        calls.append(packet)
        return 'sent'
    monkeypatch.setattr(push,'_send',mock_send)
    for _ in range(2):
        push._deliver_event(db,None,None)
    assert len(calls)==1 and calls[0]['route']=='agent' and calls[0]['id']==job['id']
    assert '星际尘埃' not in str(calls) and 'example' not in str(calls)


def test_withdraw_before_notification(owner_app,monkeypatch):
    from fairy import initiative_push as push,initiative
    from datetime import datetime, UTC
    app,c=owner_app
    db=app.state.db
    setup_search(monkeypatch,'星际尘埃')
    push.register(db,str(uuid4()),'sandbox','fake',scheduled={})
    result=send(c,'明天上午9点25，联网查星际尘埃，发给我')
    rid=result['model_route']['work_ids'][0]
    with db.tx() as s:
        r=s.get(Record,rid)
        r.payload=json.dumps({**json.loads(r.payload),'due':'2020-01-01T00:00:00+00:00'})
    asyncio.run(workbench.cycle(app.state.service))
    monkeypatch.setattr(initiative,'_pause_reason',lambda *args,**kw:None)
    with db.tx() as s:
        event=s.scalar(select(Event).filter_by(type='agent.delivered'))
        assert push._event_packet(s,event,{},datetime.now(UTC))
        s.get(Record,result['id']).revision+=1
    assert push._next_event(db,datetime.now(UTC)) is None


def test_owner_board_routes_controls_to_single_desktop_lease(owner_app):
    from fairy.home_policy import HomePreferences
    from datetime import datetime, UTC, timedelta
    app,c=owner_app
    app.state.home.configure_home(HomePreferences(enabled=True,desktop_enabled=True,activities=['game']))
    job=c.post('/v2/home/tasks',headers={'Idempotency-Key':str(uuid4())},json={
        'kind':'activity','activity':'game','space':'life',
        'due_at':(datetime.now(UTC)+timedelta(hours=2)).isoformat()}).raise_for_status().json()
    [shown]=c.get(ROOT).json()['items']
    assert shown['id']==job['id'] and shown['resource']=='desktop'
    route=ROOT+'/'+shown['id']
    assert c.post(route,json={'revision':1,'action':'hold'}).json()['status']=='waiting'
    assert c.post(route,json={'revision':1,'action':'resume'}).status_code==409
    assert c.post(route,json={'revision':2,'action':'resume'}).json()['status']=='queued'
    assert c.post(route,json={'revision':3,'action':'cancel'}).json()['status']=='cancelled'
    assert not c.get(ROOT).json()['items']


def test_sensitive_numeric_quote_never_delivered(owner_app,monkeypatch):
    app,c=owner_app
    setup_search(monkeypatch,'观测')
    async def private(hit):
        return '观测 66168711'
    monkeypatch.setattr(chat_search,'source_text',private)
    c.post(ROOT,json={'key':str(uuid4()),'topics':['观测'],'deliver':True}).raise_for_status()
    asyncio.run(workbench.cycle(app.state.service))
    [item]=c.get(ROOT).json()['items']
    assert item['reason']=='no_evidence' and 'result' not in item


def test_repeat_only_confirmed_public_topic_and_stop_on_revision(owner_app,monkeypatch):
    app,c=owner_app
    db=app.state.db
    calls=setup_search(monkeypatch,'恒星光谱')
    with db.tx() as s:
        original=db.add(s,'owner','turn',dict(text='联网查恒星光谱',reply='公开资料',owner_chat=True,
            model_route={'provider':'searxng','public_terms':'恒星光谱'}),'completed')
    result=send(c,'明天上午9点25，再查一次，用卡片形式发给我')
    [rid]=result['model_route']['work_ids']
    with db.tx() as s:
        r=s.get(Record,rid)
        assert view(r)['deliver'] and original.id in view(r)['basis']
        r.payload=json.dumps({**json.loads(r.payload),'due':'2020-01-01T00:00:00+00:00'})
        s.get(Record,original.id).revision+=1
    asyncio.run(workbench.cycle(app.state.service))
    assert not calls and c.get(ROOT).json()['items'][0]['status']=='waiting'


def test_slow_web_does_not_block_local_or_deliver_after_cancel(owner_app,monkeypatch):
    app,c=owner_app
    setup_search(monkeypatch,'测量标准')
    started,release=asyncio.Event(),asyncio.Event()
    async def blocked(hit):
        started.set()
        await release.wait()
        return '测量标准公开内容'
    monkeypatch.setattr(chat_search,'source_text',blocked)
    [web]=c.post(ROOT,json={'key':str(uuid4()),'topics':['测量标准'],'deliver':True}).json()['items']
    key=c.get(ROOT).json()['tools'][0]['key']

    async def scenario():
        active=set()
        await workbench.cycle(app.state.service,active)
        await asyncio.wait_for(started.wait(),3)
        try:
            [local]=c.post(ROOT,json={'key':str(uuid4()),'tools':[key]}).json()['items']
            await asyncio.wait_for(workbench.cycle(app.state.service),4)
            jobs={x['id']:x for x in c.get(ROOT).json()['items']}
            assert jobs[local['id']]['status']=='done'
            assert jobs[web['id']]['status']=='running'
            change={'action':'cancel','revision':jobs[web['id']]['revision']}
            c.post(ROOT+'/'+web['id'],json=change).raise_for_status()
        finally:
            release.set()
            await asyncio.gather(*active)
    asyncio.run(scenario())
    with app.state.db.sessions() as s:
        assert s.get(Record,web['id']).status=='cancelled'
        assert not s.scalar(select(Event).filter_by(type='agent.delivered'))


def test_worker_drains_scheduled_results_between_reflections(owner_app, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from fairy import initiative, initiative_push as push, worker
    from fairy.store import now

    app, client = owner_app
    db = app.state.db
    setup_search(monkeypatch, '星际尘埃')
    push.register(db, str(uuid4()), 'sandbox', 'fake', scheduled={})
    monkeypatch.setenv('FAIRY_APNS_CERT_FILE', __file__)
    monkeypatch.setattr(initiative, '_pause_reason', lambda *a, **kw: None)
    monkeypatch.setattr(worker.live_priority, 'busy', lambda *a, **kw: True)
    packets = []
    monkeypatch.setattr(push, '_send', lambda cert, key, target, packet, rid: packets.append(packet) or 'sent')
    ids = set()
    for _ in range(7):
        body = {'key': str(uuid4()), 'topics': ['星际尘埃'], 'deliver': True}
        [job] = client.post(ROOT, json=body).raise_for_status().json()['items']
        ids.add(job['id'])
    with monkeypatch.context() as idle:
        idle.setattr(worker.live_priority, 'busy', lambda *a, **kw: False)
        for _ in ids:
            asyncio.run(workbench.cycle(app.state.service))
    assert all(r['status'] == 'done' for r in client.get(ROOT).json()['items'])
    for i in range(8):
        assert worker.run_cycle(db, SimpleNamespace(enforce_budget=lambda: []),
                                tmp_path, now(), i, check_initiative=False)
    assert len(packets) == len(ids) and {p['id'] for p in packets} == ids
    assert '星际尘埃' not in str(packets)
