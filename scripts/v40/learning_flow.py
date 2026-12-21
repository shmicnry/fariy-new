"""Run with python -m pytest -q -s scripts/v40/learning_flow.py and a disposable DB.
The examiner supplies offline pages, never hints, history, validation results or recipes.
"""
import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.engine import make_url

from fairy import browser_session, web_search
from fairy.models import ModelRouter
from fairy.store import Record
from tests.conftest import cleanup_postgres_schemas, isolated_runtime, owner_app  # noqa: F401
from tests.test_chat_douyin import desktop, send


def setup_module():
    db = make_url(os.environ["FAIRY_TEST_POSTGRES_URL"])
    socket = Path(db.query.get("host", "")).resolve()
    if db.host or not socket.is_relative_to("/private/tmp"):
        raise RuntimeError("Use a disposable Unix-socket database in /private/tmp")


def test_from_owner_turn_to_verified_method_and_back(monkeypatch, owner_app):
    app, client = owner_app
    desktop(client)
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "1")
    monkeypatch.setattr(web_search, "_RUNTIME", Path(os.environ["PLAYWRIGHT_MODULE"]).parent.parent)
    calls = []
    moves = []
    sites = {k: "https://"+uuid4().hex+".example/public" for k in "abcdef"}
    query = "展览"

    async def hits(*args, **kwargs):
        return web_search.clean({"results": [dict(url=url,title=query)]})

    async def keywords(self, topic, **kw):
        return query + "清单"

    class OfflineWindow:
        def __init__(self, address, grant):
            assert address == url and grant

        def close(self):
            pass

        async def exchange(self, command, valid):
            request = json.loads(command)
            assert valid() and request["url"] == url and request["lesson"]["query"] == query
            process = await asyncio.create_subprocess_exec(
                "node", str(Path(__file__).with_suffix(".cjs")), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE)
            raw, _ = await process.communicate(json.dumps(dict(request=request,markup=page)).encode())
            assert process.returncode == 0 and valid()
            report = json.loads(raw)
            result = report["result"]
            if "moves" in report:
                moves.append(report["moves"])
            calls.append((request["lesson"]["hints"], result.get("catalogue", {})))
            return result

    monkeypatch.setattr(ModelRouter, "public_search_keywords", keywords)
    monkeypatch.setattr(web_search, "search", hits)
    monkeypatch.setattr(browser_session, "Window", OfflineWindow)

    def methods():
        with app.state.service.db.sessions() as session:
            records = list(session.scalars(select(Record).filter_by(scope="method_private")))
            assert all(token not in row.payload for row in records for token in ("example", query, "item", "record"))
            return {json.loads(r.payload)["method"]: (r.id, r.revision, [v[2] for v in json.loads(r.payload)["events"]])
                    for r in records}

    for i, (site, shape) in enumerate([
        ("a", "article"), ("b", "article"), ("c", "article"), ("a", "list"), ("c", "list"),
        ("b", "article"), ("b", "table"), ("d", "gate"), ("e", "grid"), ("f", "grid"), ("f", "grid")]):
        url = sites[site]
        records = [(f"item{x}", "record"+uuid4().hex[:6]) for x in range(21 if shape=="grid" else 4)]
        body = "".join({
            "article": f"<article><h3>{k}</h3><span>{v}</span></article>",
            "list": f"<li><strong>{k}</strong> {v}</li>",
            "table": f"<tr><td>{k}</td><td>{v}</td></tr>",
            "grid": f'<div role="row" aria-rowindex="{n}"><span role="gridcell">{k}</span><span role="gridcell">{v}</span></div>',
            "gate": '<input type="password">'
        }[shape] for n, (k,v) in enumerate(records,1))
        if shape=="grid":
            body = (f'<div id="pane" role="grid" aria-label="{query}" aria-colcount="2" aria-rowcount="{len(records)}" '
                    'style="height:120px;overflow:auto"><div id="area" style="height:720px"></div></div>'
                    f'<template id="source">{body}</template><script>'
                    'const rows = [...source.content.children]; window.moves=0;'
                    'function draw(){const i=Math.min(rows.length-5,Math.floor(pane.scrollTop/30));'
                    'area.style.paddingTop=(i*30)+"px";area.style.boxSizing="border-box";'
                    'area.replaceChildren(...rows.slice(i,i+5).map(n=>n.cloneNode(true)));}'
                    'draw();pane.onscroll=()=>{window.moves++;draw()};</script>')
        else:
            tag = {"list":"ul","table":"table"}.get(shape,"section")
            body = f"<p>Total 4</p><{tag}>{body}</{tag}>"
        page = f"<title>{query}</title><main><h1>{query}</h1>{body}</main>"
        before = methods()
        answer = send(client, "联网查"+query+"清单")
        assert len(calls) == i+1
        hints, observed = calls[-1]
        trace = answer["model_route"]["decision"]
        after = methods()
        print(i, site, shape, trace["state"], observed.get("probes"), trace["learned"], flush=True)
        if shape == "gate":
            assert not observed and not trace["learned"] and after == before
            continue
        card = answer["dynamic_card"]
        assert card["destinations"]["source"] == url
        assert all(k in str(card) and v in str(card) for k,v in records)
        if shape == "grid":
            assert trace["state"] == "partial" and "总数未核实" in str(card)
        else:
            assert trace["state"] == "verified"
        if i == 0:
            assert not hints and not trace["learned"]
        elif i in (1,2,5):
            assert hints[0] == ["article"] and trace["learned"]
            assert observed["probes"] < calls[0][1]["probes"]
        elif i in (3,4):
            assert "correct" in trace["steps"] and not trace["learned"]
            assert after["article"][2][-1] is False
        elif i == 6:
            # A table found before even trying the prior article is not a failed article trial.
            assert not observed["attempted"] and after["article"] == before["article"]
        elif i == 8:
            assert not trace["learned"] and "table-index" in after
        elif i == 9:
            assert trace["learned"] and ["table"] in hints and ["table","index"] in hints
            key, revision, values = after["table-index"]
            assert values == [True, True]
            client.post("/v2/cognition/methods/"+key,json={"action":"forget","revision":revision}).raise_for_status()
            assert "table-index" not in methods()
        elif i == 10:
            assert ["table","index"] not in hints and not trace["learned"]
            assert after["table-index"][2] == [True]
            print("grid scroll events (cold, transfer, forgotten)", moves)
            assert moves[0] == moves[2] > moves[1] > 0
