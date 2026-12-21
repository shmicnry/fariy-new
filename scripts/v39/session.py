"""Run the actual API lifespan twice with disposable schema and a synthetic transport."""
import os
import time
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from fairy.app import create_app
from tests.db import postgres_url, cleanup_schemas
from tests.test_language_tools import plan
from tests.test_v18_cognition import send
from tests.test_v36_decision import pair


def run():
    os.environ["FAIRY_OLLAMA_MODEL"] = "offline_fixture"
    url = postgres_url()
    headers = {"Authorization":"Bearer isolated"}
    root = "/v2/agent/tasks"
    selected = []
    def answer(req):
        print("catalog",len(req.content),[s["tool"] in req.content.decode() for s in selected],flush=True)
        assert selected and all(s["tool"] in req.content.decode() for s in selected)
        return plan(selected,reply="虚构结果")
    def instance():
        app = create_app(url,token="isolated",transport=httpx.MockTransport(answer))
        app.state.voice.warm_up = lambda: None
        return app

    app = instance()
    with TestClient(app, headers=headers) as c:
        words, calls, values = pair(app)
        for tool in app.state.read_tools.tools.values():
            if tool.family == "new_family":
                selected.append({"tool":tool.key,"subject":tool.label})
        response = send(c,words[2:]+"，现在分别有多少")
        print("proposal",response.get("model_route",{}).get("provider"),response.get("error"),response.get("status"),"reads",len(calls),flush=True)
        assert "42m" in response["reply"] and "10m" in response["reply"] and len(calls)==4
        assert "虚构" not in response["reply"]
        assert "offline_fixture" in send(c, "刚才用的是哪个模型")["reply"]
        keys = [t["key"] for t in c.get(root).json()["tools"] if t["key"].startswith("host_")]
        request = {"tools":keys,"key":str(uuid4())}
        # Only queue while a foreground lease exists.
        from fairy import live_priority
        key = str(uuid4())
        live_priority._touch(app.state.db,key,"start")
        rows = c.post(root,json=request).json()["items"]
        assert len(rows)>=2 and all(r["status"]=="queued" for r in rows)
        time.sleep(2.3)
        assert rows==c.get(root).json()["items"][::-1]
    live_priority._touch(app.state.db,key,"close")
    app.state.db.engine.dispose()
    app = instance()
    with TestClient(app, headers=headers) as c:
        t = time.perf_counter()
        while time.perf_counter()-t < 15:
            final = c.get(root).json()["items"]
            if all(i["status"]=="done" for i in final):
                break
            time.sleep(.2)
        assert {i["id"] for i in final}=={i["id"] for i in rows}
        assert all(i["attempts"]==1 and i["result"] and i["method"] for i in final)
        assert len(c.post(root,json=request).json()["items"])==len(rows)
        assert len(c.get(root).json()["items"])==len(rows)
        print("restart",len(rows),"host reads, done once, seconds",round(time.perf_counter()-t,2))
    app.state.db.engine.dispose()


if __name__=="__main__":
    try:
        run()
    finally:
        cleanup_schemas()
