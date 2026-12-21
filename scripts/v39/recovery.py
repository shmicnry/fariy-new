"""Disposable five-goal crash test. Only synthetic effects, no production scheduler."""

import asyncio
import os
import subprocess
import sys

from datetime import UTC, datetime, timedelta

from tests.db import postgres_url, cleanup_schemas
from fairy.store import Store


def interrupted(db):
    from fairy.workbench import Queue
    q = Queue(db)
    from fairy.workbench import KIND
    with db.tx() as s:
        ids = [db.add(s, 'owner', KIND, dict(goal=k, tool='measure' if k in ('web','file') else 'fixture', resource=k, attempts=0,
                      due=datetime.now(UTC).isoformat()), 'queued').id
               for k in ('login','web','file','desktop','timer')]
    q.transition(ids[0],1,'hold')
    q.transition(ids[4],1,'move',when=datetime.now(UTC)+timedelta(hours=1))
    for _ in (1,2):
        item = q.take('measure')
        assert item['goal'] in ('web','file')
    os._exit(0)


async def trial(url):
    from fairy.workbench import Queue
    db = Store(url)
    subprocess.run([sys.executable,__file__,'--child',url], check=True)
    q = Queue(db)
    items = {v['goal']:v for v in q.items()}
    assert items['login']['status']=='waiting' and items['timer']['revision']==2
    assert sum(x['status']=='running' for x in items.values())==2
    assert not q.take('measure',busy=True)
    q.transition(items['desktop']['id'],1,'cancel')
    q.recover(datetime.now(UTC)+timedelta(minutes=10))
    seen = []
    async def execute():
        item = q.take('measure')
        assert item['goal'] in ('web','file')
        seen.append(item['id'])
        await asyncio.sleep(.01)
        assert len(seen)==2
        q.finish(item, 'offline', '')
        retry=q.take('measure')
        assert retry['id']==item['id']
        q.finish(retry,'done',item['goal'])
        assert not q.finish(item,'done','duplicate')
    await asyncio.gather(execute(),execute())
    assert not q.take('measure')
    assert sorted(x['status'] for x in q.items())==['cancelled','done','done','queued','waiting']
    db.engine.dispose()


if __name__=='__main__':
    if '--child' in sys.argv:
        interrupted(Store(sys.argv[-1]))
    else:
        try:
            for i in range(int(sys.argv[1])):
                asyncio.run(trial(postgres_url()))
                print('PASS',i+1,flush=True)
        finally:
            cleanup_schemas()
