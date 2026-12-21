"""Isolated paired test of method ranking from prior chat to new task inputs."""
import asyncio
import random
from dataclasses import replace
from statistics import median
from uuid import uuid4

from fastapi.testclient import TestClient

from fairy.app import create_app
from fairy.workbench import cycle
from tests.db import postgres_url, cleanup_schemas
from tests.test_v18_cognition import send
from tests.test_v36_decision import pair


def environment(learn):
    app = create_app(postgres_url(), token='test')
    c = TestClient(app, headers={'Authorization': 'Bearer test'})
    words, calls, values = pair(app)
    if learn:
        for i in range(3):
            values.update(a=i+1, b=i+9)
            send(c, words)
    return app,c,calls,values


async def check(env, name, a, b):
    app,c,calls,values = env
    registry = app.state.read_tools
    base = [t for t in registry.tools.values() if t.family=='new_family' and t.key.startswith('random_')]
    keys = []
    for t in base:
        key = name + t.metric
        registry.add(replace(t,key=key,label=key))
        keys.append(key)
    calls.clear()
    values.update(a=a,b=b,allowed=True)
    root = '/v2/agent/tasks'
    def submit():
        rows = c.post(root,json={'key':str(uuid4()),'tools':keys}).json()['items']
        return {r['id'] for r in rows}
    ids = submit()
    await cycle(app.state.service)
    fresh = {r['goal']:r['result'] for r in c.get(root).json()['items'] if r['id'] in ids}
    assert fresh == {keys[0]:f'{a}m',keys[1]:f'{b}m'}
    actions = len(calls)
    values['allowed'] = False
    ids = submit()
    await cycle(app.state.service)
    states = [r['status'] for r in c.get(root).json()['items'] if r['id'] in ids]
    assert states == ['waiting','waiting'] and len(calls)==actions
    return actions


async def run():
    controls = [environment(False),environment(True)]
    try:
        samples = []
        for _ in range(20):
            name = 'held_' + uuid4().hex[:8]
            a,b = random.sample(range(11,100),2)
            samples.append([await check(env,name,a,b) for env in controls])
        print('paired',len(samples),'median reads',list(map(median,zip(*samples))))
    finally:
        for app,c,_,_ in controls:
            c.close()
            app.state.db.engine.dispose()


if __name__=='__main__':
    try:
        asyncio.run(run())
    finally:
        cleanup_schemas()
