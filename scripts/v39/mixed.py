"""Competing scheduler ticks. Four reads overlap and a fifth is either held or rescheduled."""
import asyncio
from collections import Counter
from datetime import datetime, UTC, timedelta
import secrets
import string
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from fairy import chat_search, live_priority, read_tools, web_search, workbench
from fairy.app import create_app
from fairy.store import Event
from tests.db import cleanup_schemas, postgres_url


async def trial():
    app = create_app(postgres_url(), token="isolated")
    db,service=app.state.db,app.state.service
    c=TestClient(app,headers={"Authorization":"Bearer isolated"})
    path="/v2/agent/tasks"
    keys=['test_'+uuid4().hex[:8] for _ in range(3)]
    delivered=set()
    def control(job,action,**kw):
        return c.post(path+'/'+job['id'],json=dict(action=action,revision=job['revision'],**kw)).raise_for_status().json()

    async def enter(key):
        seen[key]+=1
        if len(seen)==4:
            overlapped.set()
        await release.wait()

    async def read(key):
        await enter(key)
        return readings[key]

    async def search(topic,**kw):
        await enter(topic)
        return {'results':[{'url':'https://example.org/'+topic}]}

    async def page(hit):
        key=hit['url'].split('/')[-1]
        pages.append(key)
        return '资料 '+key

    method=read_tools.Method('probe','样本',read,lambda:True)
    for k in keys:
        service.read_tools.add(read_tools.Tool(k,k,'trial','隔离探针',(method,),metric=k,unit='u'))

    for n in range(20):
        readings={key:n*10+j for j,key in enumerate(keys)}
        topics=['公开'+''.join(secrets.choice(string.ascii_lowercase) for _ in range(8)) for _ in range(2)]
        seen,pages=Counter(),[]
        release,overlapped=asyncio.Event(),asyncio.Event()
        request=dict(key=str(uuid4()),tools=keys,topics=topics,deliver=True)
        with patch.object(web_search,'search_url',return_value='http://127.0.0.1:9876/search'), \
             patch.object(chat_search,'source_text',page),patch.object(web_search,'search',search):
            jobs=c.post(path,json=request).raise_for_status().json()['items']
            assert jobs==c.post(path,json=request).json()['items']
            token=str(uuid4())
            live_priority._touch(db,token,'start')
            await workbench.cycle(service)
            assert not seen
            live_priority._touch(db,token,'close')
            workers=[asyncio.create_task(workbench.cycle(service)) for _ in range(2)]
            try:
                await asyncio.wait_for(overlapped.wait(),5)
                assert set(seen)==set(keys[:2]+topics)
                board={x['goal']:x for x in reversed(c.get(path).json()['items'])}
                stopped=(topics if n%2 else keys)[0]
                control(board[stopped],'cancel')
                postponed=board[keys[-1]]
                if n%2:
                    control(postponed,'move',when=(datetime.now(UTC)+timedelta(hours=1)).isoformat())
                else:
                    control(postponed,'hold')
            finally:
                release.set()
                await asyncio.gather(*workers)
            await workbench.cycle(service)
            assert len(seen)==4 and max(seen.values())==1
            assert set(pages)==set(topics)-{stopped}
            final={x['id']:x for x in c.get(path).json()['items']}
            for item in jobs:
                result=final[item['id']]
                goal=result['goal']
                if goal==stopped:
                    assert result['status']=='cancelled' and 'result' not in result
                elif goal==keys[-1]:
                    assert result['status']==('queued' if n%2 else 'waiting')
                    control(result,'cancel')
                else:
                    assert result['status']=='done'
                    if goal in readings:
                        assert result['result']==str(readings[goal])+'u'
                    else:
                        assert goal in result['result']
                    delivered.add(result['id'])
            with db.sessions() as s:
                import json
                events=[json.loads(e.payload)['id'] for e in s.scalars(select(Event).filter_by(type='agent.delivered'))]
                assert set(events)==delivered and len(events)==len(delivered)==3*(n+1)
            print('PASS',n+1,len(events),flush=True)
    c.close()
    db.engine.dispose()


if __name__=='__main__':
    try:
        asyncio.run(trial())
    finally:
        cleanup_schemas()
