"""Fresh scheduler instance, real timer, DB and HTTP, synthetic hosts. No external delivery."""
import asyncio
from datetime import datetime, timedelta, UTC
import os
import string
import secrets
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from fairy import chat_search, initiative, initiative_push, web_search
from fairy.app import create_app
from tests.db import postgres_url, cleanup_schemas


def app(db):
    instance = create_app(db, token='trial')
    instance.state.voice.warm_up = lambda: None
    return instance


def main():
    root = '/v2/agent/tasks'
    db = postgres_url()
    headers = {'Authorization':'Bearer trial'}
    device = str(uuid4())
    topics = ['样本'+''.join(secrets.choice(string.ascii_lowercase) for _ in range(8)) for _ in range(2)]
    seen, packets = [], []
    first = app(db)
    with TestClient(first,headers=headers) as c:
        initiative_push.register(first.state.db,device,'sandbox','fixture',scheduled={})
        inventory = c.get(root).json()
        keys = [t['key'] for t in inventory['tools'] if t['key'].startswith('host_')][:3]
        assert len(keys)==3
        due = datetime.now(UTC)+timedelta(seconds=5)
        body = dict(tools=keys,topics=topics,deliver=True,key=str(uuid4()),when=due.isoformat())
        jobs=c.post(root,json=body).raise_for_status().json()['items']
        assert len(jobs)==5 and all(i['status']=='queued' for i in jobs)
    first.state.db.engine.dispose()

    async def search(query, **kwargs):
        assert query in topics and datetime.now(UTC)>=due
        seen.append(query)
        return {'results':[{'url':'https://example.org/'+query}]}

    async def page(hit):
        await asyncio.sleep(.1)
        return hit['url'].split('/')[-1]+' 的公开摘要'

    def mock_push(cert,key,target,packet,rid):
        assert target['token']=='fixture' and packet['route']=='agent' and not any(t in str(packet) for t in topics)
        packets.append((packet['id'],rid))
        return 'sent'

    second=app(db)
    with patch.object(web_search,'search',search), patch.object(chat_search,'source_text',page), \
         patch.object(initiative,'_pause_reason',return_value=None), patch.object(initiative_push,'_send',mock_push), \
         TestClient(second,headers=headers) as c:
        start=monotonic()
        while monotonic()-start<30:
            items=c.get(root).raise_for_status().json()['items']
            if all(i['status']=='done' for i in items):
                break
            assert all(i['status'] in ('running','queued','done') for i in items), [i.get('reason') for i in items]
            import time
            time.sleep(.2)
        assert sorted(seen)==sorted(topics) and len(items)==5
        assert all(i['attempts']==1 and datetime.fromisoformat(i['observed'])>=due for i in items)
        assert all(i['goal'] in i['result'] for i in items if i['resource']=='web')
        assert {i['id'] for i in items}=={i['id'] for i in c.post(root,json=body).json()['items']}
        for _ in range(7):
            initiative_push._deliver_event(second.state.db,None,None)
        assert len(packets)==len(set(packets))==5
        assert {p[0] for p in packets}=={i['id'] for i in items}
        print('restart, 5 completed, 5 anonymous test packets, max delay from due (s)',
              round(max((datetime.fromisoformat(i['observed'])-due).total_seconds() for i in items),2))
    second.state.db.engine.dispose()


if __name__=='__main__':
    assert os.environ.get('FAIRY_TEST_POSTGRES_URL')
    try:
        with patch.object(web_search,'search_url',return_value='http://127.0.0.1:9000/search'):
            main()
    finally:
        cleanup_schemas()
