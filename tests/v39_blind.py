"""Explicit-only V39 trial. Supply fresh signed native receipts and an offline Chrome run."""
import asyncio
import json
import os
import string
from pathlib import Path
from random import SystemRandom
import subprocess
import sys
from datetime import datetime, timedelta, UTC
from uuid import uuid4

from fastapi import HTTPException
import pytest
from sqlalchemy import select
from fairy import software_engine, workbench, media_extract, chat_search, web_search
from fairy.store import Record, Event, view
from tests.test_desktop_learning import Surface
from tests.test_v18_cognition import send
from tests.test_v19_resources import sample, say, await_result
from tests.test_v36_decision import pair
from tests.test_agent_delivery import ROOT, setup_search

rand = SystemRandom()


def label():
    # Stay within the public test namespace. Long random decimal runs are private by policy.
    return ''.join(rand.choices(string.ascii_lowercase, k=8))


@pytest.mark.parametrize("n", range(10))
def test_desktop(n):
    if n < 8:
        lines = (Path(os.environ['V39_TRIAL']) / f'cert{n+1}').read_text().splitlines()
        assert lines.count('created')>=1
        assert lines.count('created')==lines.count('closed true')==lines.count('reobserve+restore true')
        assert not any(x.startswith('stopped') for x in lines)
        assert all(x in lines for x in ('permissions true true','content true','resize true',
                                        'reobserve+restore true','closed true')), lines
        return
    ui = Surface()
    ui.gate = ['请先登录','安全验证'][n-8]
    with pytest.raises(HTTPException) as blocked:
        software_engine.solve(ui,'find',label(),lambda:None)
    assert not ui.actions and blocked.value.detail == ['login_required','verification_required'][n-8]


@pytest.mark.parametrize("n", range(10))
def test_browser(n):
    rows = json.loads((Path(os.environ['V39_TRIAL']) / 'webblind.json').read_text())
    row = rows[n]
    assert row['n'] == n and row['passed']
    assert row.get('count') == (4+(row['seed']+n)%6 if n<8 else None)


@pytest.mark.parametrize("n", range(10))
def test_files(owner_app, tmp_path, n):
    _, c = owner_app
    tool = media_extract._ffmpeg()
    assert tool
    name = 'clip-' + uuid4().hex[:10] + '.mp4'
    if n < 8:
        content = sample(tool,tmp_path/name,rand.randrange(220,880))
    else:
        content = os.urandom(512) if n==8 else b'not valid video ' + uuid4().bytes
    args = {'path':name}
    c.put('/v2/files/content', params=args, content=content).raise_for_status()
    text = f'帮我把这段视频压到{1+n%3}MB以内，保留声音，不动原件'
    result = await_result(c, say(c,text,media_type='video',media_ref=name))
    assert c.get('/v2/files/content', params=args).content == content
    copies = [i for i in c.get('/v2/files').json() if i['name'] != name]
    if n>=8:
        assert not copies and '已核验' not in (result.get('reply') or '')
        return
    [copy] = copies
    assert copy['name'] in result['reply'] and copy['size'] <= (1+n%3)*1000000
    artifact = c.get('/v2/files/content',params={'path':copy['name']}).raise_for_status().content
    assert len(artifact)<len(content)
    subprocess.run([tool,'-v','error','-xerror','-i','pipe:0','-map','0:a','-map','0:v','-f','null','-'],
                   input=artifact,check=True)


@pytest.mark.parametrize("n", range(10))
def test_context(owner_app,n):
    app,c = owner_app
    words,calls,values = pair(app)
    a,b,c2 = rand.sample(range(10,95),3)
    values.update(a=a,b=b)
    first = send(c,words)
    assert f'{a}m' in first['reply']
    calls.clear()
    values['a'] = c2
    sid = None
    if n==8:
        sid = c.post('/v2/sessions',json={}).json()['session_id']
    if n==9:
        with app.state.db.tx() as s:
            r = s.get(Record,first['id'])
            r.payload = json.dumps({**json.loads(r.payload),'hidden_roles':['assistant']})
    second = send(c,'那合计呢' if n%2 else '那相差多少呢',sid=sid)
    if n>=8:
        assert not calls and first['id'] not in second.get('source_ids',[])
        return
    assert first['id'] in second['source_ids'] and calls
    assert str(c2+b if n%2 else abs(c2-b))+'m' in second['reply']


@pytest.mark.parametrize("n", range(10))
def test_perception(owner_app,n):
    app,c = owner_app
    words,calls,values = pair(app)
    a,b = rand.sample(range(5,97),2)
    values.update(a=a,b=b,primary=bool(n%2),allowed=n!=8)
    keys = [k for k,t in app.state.read_tools.tools.items() if t.family=='new_family']
    c.post(ROOT,json={'tools':keys,'key':str(uuid4())}).raise_for_status()
    if n==9:
        values['a']=values['b']=999
    asyncio.run(workbench.cycle(app.state.service))
    items = c.get(ROOT).json()['items']
    assert len(items)==2
    if n>=8:
        assert all(x['status']=='waiting' and 'result' not in x for x in items)
        if n==8:
            assert not calls
    else:
        assert {x['result'] for x in items} == {f'{a}m',f'{b}m'}
        assert len(calls)==(2 if n%2 else 4)


def worker():
    from fairy.app import create_app
    from unittest.mock import patch
    app = create_app(os.environ['V39_DB'],token='fixture')
    async def search(keyword, **kwargs):
        return {'results':[{'url':'https://example.org/a'},{'url':'https://example.net/b'}]}
    async def read(hit):
        return os.environ['V39_DOCUMENT'] if 'net' in hit['url'] else None
    with patch.object(web_search,'search_url',return_value='http://127.0.0.1:9012/search'), \
         patch.object(web_search,'search',search), patch.object(chat_search,'source_text',read):
        asyncio.run(workbench.cycle(app.state.service))
        asyncio.run(workbench.cycle(app.state.service))


@pytest.mark.parametrize("n", range(10))
def test_cross_process(owner_app,n,monkeypatch):
    app,c=owner_app
    db=app.state.db
    topic='样本'+label()
    ref=label()
    calls=setup_search(monkeypatch,topic)
    request=send(c,'明天上午9点25，联网查'+topic+'，发给我')
    [rid]=request['model_route']['work_ids']
    asyncio.run(workbench.cycle(app.state.service))
    assert not calls
    with db.tx() as s:
        r=s.get(Record,rid)
        r.payload=json.dumps({**json.loads(r.payload),'due':(datetime.now(UTC)-timedelta(seconds=1)).isoformat()})
        if n==9:
            orig=s.get(Record,request['id'])
            orig.revision+=1
    if n==8:
        c.post(ROOT+'/'+rid,json={'action':'cancel','revision':1}).raise_for_status()
    env=dict(os.environ,V39_DB=db.engine.url.render_as_string(hide_password=False),
             V39_DOCUMENT='新发布 '+topic+' 核验编号 '+ref)
    subprocess.run([sys.executable,__file__],env=env,check=True,timeout=65)
    with db.sessions() as s:
        item=view(s.get(Record,rid))
        events=list(s.scalars(select(Event).filter_by(type='agent.delivered')))
        if n>=8:
            assert not events and not item.get('delivery_id') and item['status'] in ('cancelled','waiting')
            return
        assert len(events)==1 and item['attempts']==1, (item['status'],item.get('reason'))
        turn=view(s.get(Record,item['delivery_id']))
        assert ref in turn['reply'] and turn['source_ids']==[request['id']]


if __name__=='__main__':
    worker()
