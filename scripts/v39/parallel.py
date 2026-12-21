"""Synthetic registration, real HTTP handlers, PostgreSQL leases, and real planner."""
import asyncio
from time import perf_counter
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient

from fairy import live_priority, read_tools, workbench
from fairy.app import create_app
from tests.db import cleanup_schemas, postgres_url


async def main():
    app = create_app(postgres_url(), token="fixture")
    db = app.state.db
    service = app.state.service
    root = "/v2/agent/tasks"
    client = TestClient(app, headers={"Authorization": "Bearer fixture"})
    delays = {k: [] for k in ("accept", "first", "cancel", "complete")}
    active = set()

    async def sample(key):
        active.add(key)
        seen.append(key)
        assert len(active) <= 2
        if len(active) == 2:
            parallel.set()
        try:
            await release.wait()
            return current[key]
        finally:
            active.remove(key)

    keys = ["metric_" + uuid4().hex[:10] for _ in range(5)]
    methods = (read_tools.Method("sample", "采样", sample, lambda: True),)
    for key in keys:
        service.read_tools.add(read_tools.Tool(key, key, "series", "测试", methods, metric=key, unit="u"))

    try:
        for i in range(20):
            current = {key: i*10+n for n,key in enumerate(keys)}
            seen = []
            parallel,release = asyncio.Event(),asyncio.Event()
            call = SimpleNamespace(closed=False)
            live_priority.start(db, call)
            try:
                assert live_priority.busy(db)
                t = perf_counter()
                body = {"key": str(uuid4()), "tools": keys}
                items = client.post(root,json=body).json()["items"]
                delays["accept"].append(perf_counter()-t)
                assert items == client.post(root,json=body).json()["items"]
                await workbench.cycle(service)
                assert not seen
            finally:
                live_priority.stop(call)
            running = asyncio.create_task(workbench.cycle(service))
            await asyncio.wait_for(parallel.wait(), 4)
            delays["first"].append(perf_counter()-t)
            row = next(r for r in client.get(root).json()["items"] if r["status"]=="running")
            stop = perf_counter()
            status = client.post(root+"/"+row["id"],json={"action":"cancel","revision":row["revision"]})
            assert status.json()["status"]=="cancelled"
            delays["cancel"].append(perf_counter()-stop)
            release.set()
            await running
            await workbench.cycle(service)
            await workbench.cycle(service)
            delays["complete"].append(perf_counter()-t)
            assert sorted(seen) == sorted(keys)
            results = {v["id"]:v for v in client.get(root).json()["items"]}
            for item in items:
                result = results[item["id"]]
                if item["id"] == row["id"]:
                    assert result["status"]=="cancelled" and "result" not in result
                else:
                    assert result["status"]=="done" and result["result"] == str(current[item["goal"]])+"u"
            print("PASS", i+1, flush=True)
        for label, values in delays.items():
            print(label,"p95 ms",round(1000*sorted(values)[18]),"max",round(1000*max(values)))
    finally:
        client.close()
        db.engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    finally:
        cleanup_schemas()
