from sqlalchemy import select

from fairy import browser_session, method_memory, web_search
from fairy.models import ModelRouter
from fairy.store import Record
from tests.test_chat_douyin import desktop, send


def test_discovered_recipe_survives_new_goal_and_repair(owner_app, monkeypatch):
    app, client = owner_app
    desktop(client)
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "1")
    calls = []

    async def hits(*args, **kwargs):
        return web_search.clean({"results": [dict(url="https://item.example/list", title="灯具")]})

    async def keywords(self, topic, **kw):
        return topic

    async def read(grant, valid, **args):
        assert grant and valid()
        goal = args.get("lesson") or {}
        calls.append(goal)
        variant = 'article' if len(calls) < 3 else 'table'
        return dict(attempts=[], catalogue=dict(url=args['url'], used=['query'],bound=[goal['query']],attempted=goal['hints'][0] if goal['hints'] else [], complete=True, total=2,
                    title=goal.get("query",""), scope=goal.get("query","")+" 共 2 条",
                    recipe=['query','search',variant], repaired=len(calls)==3, reused=len(calls) in (2,4), rows=[
                        dict(label="甲款", detail="33元",href="https://item.example/item/1"),
                        dict(label="乙款", detail="54元",href="https://bad.example/order")])), None

    monkeypatch.setattr(ModelRouter, "public_search_keywords", keywords)
    monkeypatch.setattr(web_search, "search", hits)
    monkeypatch.setattr(browser_session, "open_page", read)
    monkeypatch.setattr(web_search, "read_page", lambda url: "")
    for i, subject in enumerate(["台灯","落地灯","吊灯","壁灯"]):
        answer = send(client, "帮我查一下"+subject+"价格")
        assert answer.get("dynamic_card",{}).get("family")=="catalog"
        assert calls[-1]["query"] == subject
        assert answer["model_route"]["decision"]["state"]=="verified"
        assert answer['dynamic_card']['destinations']['items']==['https://item.example/item/1','']
        if i:
            assert calls[-1]['hints'][0][-1]==('table' if i==3 else 'article')
    again = send(client,"整理成卡片")
    assert again["dynamic_card"]["destinations"] == answer["dynamic_card"]["destinations"]
    service=app.state.service
    with service.db.sessions() as s:
        history=method_memory.project(s,app.state.read_tools)
        assert any(m["successes"]==2 and m["failures"]==1 for m in history)
        records=[r.payload for r in s.scalars(select(Record).filter_by(scope="method_private"))]
        assert not any("灯" in x or "example" in x or "33元" in x for x in records)
    item=next(m for m in history if m["failures"])
    assert client.post("/v2/cognition/methods/"+item["id"],json={"action":"forget","revision":item["revision"]}).status_code==200


def test_scope_refresh_counts_and_links():
    from copy import deepcopy
    from datetime import date
    from fairy import web_skills as w
    task = w.goal("灯具", date(2027,4,2), {})
    url = "https://list.example/prices"
    data = dict(url=url, title="灯具", recipe=["query","day","search","list"],
                used=["query","day"], bound=["灯具","2027-04-02"], total=2, complete=True,
                scope="灯具 2027-04-02 共计 2 条",
                rows=[dict(label="A",detail="10元",href=url+"/a"),
                      dict(label="B",detail="20元",href=url+"/b")])
    assert w.evaluate(data,url,task)[2]
    for patch in (dict(url="https://evil.example/"), dict(scope="灯具 2027-04-01 共计2条"),
                  dict(used=["day"]),dict(bound=["灯具","2027-04-01"]),dict(blocked=True),
                  dict(recipe=["query","click","purchase"]),dict(recipe=["query-day","search","list"]),
                  dict(rows=data["rows"]*2),dict(rows=[dict(label="A",detail="历史价格10元")])):
        assert not w.evaluate(dict(data,**patch),url,task),patch
    for patch in (dict(total=4),dict(scope="灯具 2027-04-02"),dict(scope="灯具 2027-04-02 共计3条"),dict(complete=False)):
        answer=w.evaluate(dict(data,**patch),url,task)
        assert not answer or not answer[2]
    a=deepcopy(data)
    a["rows"][0]["href"]="https://evil.example/b"
    assert w.evaluate(a,url,task)[1]["destinations"]["items"] == ["",url+"/b"]
    for target in (url+"?redirect=1",url+"?token=secret",url+"/%2570ayment",url+"#go",
                   url+"/%EF%BC%8F%00",url+"/%5C",url+"/"+"a"*999):
        assert not w.destination(target,"list.example")


def test_search_path_uses_only_observed_get_and_rejects_external_hops():
    from fairy import web_skills as w
    task = w.goal("蓝帽",None,{})
    source = "https://public.example/"
    entry = source+"search"
    result = entry+"?q=%E8%93%9D%E5%B8%BD"
    data = dict(url=result,entry=entry,title="蓝帽",recipe=["entry","query","search","group"],
                used=["query"],bound=["蓝帽"],total=1,complete=True,scope="蓝帽 共1条",
                rows=[dict(label="大号",detail="52元",href=source+"large")])
    assert w.evaluate(data,source,task)[1]["destinations"] == {"source":result,"items":[source+"large"]}
    for patch in [dict(entry=source+"other"),dict(entry="https://evil.example/search"),
                  dict(url=result+"&other=2"),dict(url=entry+"?q=stale"),dict(entry=entry+"?t=x"),
                  dict(url="https://evil.example/search?q=%E8%93%9D%E5%B8%BD")]:
        assert not w.evaluate(dict(data,**patch),source,task)


def test_partial_then_complete_and_revoke(owner_app,monkeypatch):
    app, client=owner_app
    desktop(client)
    monkeypatch.setenv("FAIRY_SEARXNG_PORT","1")
    calls=[]
    async def hits(*args,**kw):
        return web_search.clean({"results":[dict(url=f"https://{s}.example/list",title="灯具") for s in ("a","b")]})
    async def keywords(self,topic,**kw):
        return "灯具清单"
    async def read(grant,valid,**args):
        calls.append(args["url"])
        assert grant and valid() and args["lesson"]["price"] is False
        return dict(catalogue=dict(url=args["url"],used=[],bound=[],recipe=["article"],title="灯具",
            scope="灯具 共2条",rows=[dict(label="甲",detail="新品"),dict(label="乙",detail="缺货")],
            total=2,complete=len(calls)==2)),None
    monkeypatch.setattr(ModelRouter,"public_search_keywords",keywords)
    monkeypatch.setattr(web_search,"search",hits)
    monkeypatch.setattr(browser_session,"open_page",read)
    answer=send(client,"联网查灯具清单")
    assert answer["dynamic_card"]["destinations"]["source"]=="https://b.example/list"
    assert len(calls)==2
    with app.state.service.db.sessions() as s:
        methods=method_memory.project(s,app.state.read_tools)
    assert len(methods)==1 and methods[0]["successes"]==1
    monkeypatch.setattr(browser_session,"authorization",lambda *a:None)
    async def passive(**kw):
        assert "lesson" not in kw
        return {}
    monkeypatch.setattr(web_search,"rendered_page",passive)
    monkeypatch.setattr(web_search,"read_page",lambda url:"")
    async def empty(*args):
        return None
    monkeypatch.setattr(ModelRouter,"summarize_search",empty)
    send(client,"联网查灯具清单")
    assert len(calls)==2


def test_rank_only_promotes_a_visible_observation_on_its_own_origin(monkeypatch):
    from fairy import growth, web_skills as w
    from fairy.method_memory import Rank
    same = ("query-search-table", {"first.example"}, 1, 0, False)
    other = ("query-search-group", {"other.example"}, 5, 0, False)
    paused = ("query-search-article", {"first.example"}, 0, 2, True)
    unknown = ("query-search-execute", {"first.example"}, 10, 0, False)
    def history(*args):
        for key, origins, wins, losses, stop in (other, same, paused, unknown):
            yield None, dict(method=key, origins=origins,version="1"), Rank(("id",1),wins,stop,None), wins,losses,[]
    monkeypatch.setattr(method_memory, "history", history)
    monkeypatch.setattr(growth, "settings", lambda s: ("review", 1))
    assert w.hints(w.skills(None,1,"first.example")) == [same[0].split("-"), other[0].split("-")]
    assert w.hints(w.skills(None,1,"new.example"))[0] == other[0].split("-")
    monkeypatch.setattr(growth,"settings",lambda s: ("off",2))
    assert w.skills(None,1,"first.example") == {}


def test_table_scope_certifies_visible_records_only_and_checks_every_cell():
    from fairy import web_skills as ws
    url = "https://example.org/results"
    data = dict(title="Quartz", scope="Quartz", recipe=["table"], used=[], bound=[], url=url,
                rows=[dict(label="A",detail="Price 14"),dict(label="B",detail="Price 20")],
                tableProof=[["A","14"],["B","20"]])
    goal = ws.goal("Quartz", None, {}, False)
    body, _, complete = ws.evaluate(data, url, goal)
    assert not complete and "本页表格" in body and "总数未核实" in body
    for bad in ([["A","14"]], [["A","14"],["B","2"]], [["B","20"],["A","14"]], 7):
        assert "本页表格" not in ws.evaluate(dict(data,tableProof=bad), url, goal)[0]


def test_big_table_is_chunked_without_losing_tail_or_claiming_whole_site():
    from fairy import web_skills as ws
    url = "https://example.org/results"
    goal = ws.goal("Quartz", None, {}, False)
    data = dict(title="Quartz", scope="Quartz", recipe=["table"], used=[], bound=[], url=url,
                rows=[dict(label=str(i),detail="value") for i in range(1000)],
                tableProof=[[str(i),"value"] for i in range(1000)])
    body, card, complete = ws.evaluate(data,url,goal)
    assert not complete and "已逐行核对 1000" in body
    assert card["blocks"][-2]["rows"][-1] == ["999","value"]
    assert len(card["destinations"]["items"]) == 1000
    assert not ws.evaluate(dict(data,rows=data["rows"]+[dict(label="extra",detail="X")]),url,goal)


def test_verified_table_only_teaches_structure_not_unverified_counts():
    from types import SimpleNamespace
    from fairy import web_skills as ws
    visit = SimpleNamespace(turn={"revision":3}, corrected=False, learned=False)
    data = dict(recipe=["table"], total=None, tableProof=[["one","new"],["two","new"]],
                rows=[dict(label="one",detail="new"),dict(label="two",detail="new")])
    task = ws.goal("Quartz",None,{},False)
    ws.remember(visit,1,data,{},False,task=task)
    assert [e[0].key for e in visit.trial.events] == ["table"]
    assert not visit.corrected
    ws.remember(visit,1,dict(data,reconciled=True,multiple=True),{},False,task=task)
    assert not visit.corrected and not visit.trial.events
    ws.remember(visit,1,dict(data,reconciled=True),{},False,task=task)
    assert visit.corrected
    assert "Quartz" not in str(visit.trial.events) and "one'" not in str(visit.trial.events)
    for bad in [dict(data, multiple=True), dict(data, tableProof=[]),dict(data, total=3),dict(data, recipe=["table","next"])]:
        ws.remember(visit,1,bad,{},False,task=task)
        assert not visit.trial.events
    ws.remember(visit,1,data,{},False,task=dict(task,price=True))
    assert not visit.trial.events


def test_verified_static_table_repeated_labels_and_large_page():
    from fairy import web_skills as ws
    url = "https://example.org/results"
    task = ws.goal("Mica", None, {}, False)
    data = dict(title="Mica", scope="", recipe=["table"], used=[], bound=[], url=url,
                rows=[dict(label="Series", detail=str(i)) for i in range(2411)],
                tableProof=[["Series", str(i)] for i in range(2411)])
    body, card, complete = ws.evaluate(data, url, task)
    assert not complete and "已逐行核对 2411" in body
    assert card["blocks"][-2]["rows"][-1] == ["Series", "2410"]
    assert not ws.evaluate(dict(data, tableProof=None), url, task)
    assert not ws.evaluate(dict(data, tableProof=data["tableProof"][::-1]), url, task)
    assert not ws.evaluate(dict(data, recipe=["table","next"]), url, task)
    assert not ws.evaluate(dict(data, total=2411, complete=True), url, task)
    assert not ws.evaluate(dict(data, rows=data["rows"]*5, tableProof=data["tableProof"]*5), url, task)


def test_discovered_public_directory_matches_goal_and_safe_scope_only():
    from fairy import web_skills as w
    task = w.goal("Group Q",None,{},False)
    origin = "https://public.example/"
    target = origin+"data/region/catalog"
    data = dict(url=target,entry=target,entryLabel="Group Q",recipe=["entry","table"],
                used=[],bound=[],title="Group Q",rows=[dict(label="A",detail="B")])
    assert w.evaluate(data,origin,task)[1]["destinations"]["source"] == target
    doc = origin+"v2/books/reference-7.html"
    assert w.evaluate(dict(data,entry=doc,url=doc),origin,task)[1]["destinations"]["source"] == doc
    for bad in [origin+"logout.html",origin+"books/cart.html",origin+"books/read.html?x=1","https://unrelated.example/data/catalog",origin+"delete/catalog",target+"?page=1",origin+"private/abc"]:
        assert not w.evaluate(dict(data,url=bad,entry=bad),origin,task)
    assert not w.evaluate(dict(data,entryLabel="Other"),origin,task)
    assert not w.evaluate(dict(data,title="Other"),origin,task)


def test_long_table_description_with_bounded_total_and_verified_tail():
    from fairy import web_skills as w
    task = w.goal("Topic",None,{},False)
    url = "https://public.example/list"
    long = "a"*1999 + "尾"
    data = dict(url=url,title="Topic", recipe=["table"], used=[],bound=[],
                rows=[dict(label="A",detail=long)],tableProof=[["A",long]])
    body,card,_ = w.evaluate(data,url,task)
    assert long in body and card["blocks"][1]["rows"][1][1] == long
    assert not w.evaluate(dict(data,rows=[dict(label="A",detail=long+"x")]),url,task)
    assert not w.evaluate(dict(data,rows=[dict(label=str(i),detail=long) for i in range(201)]),url,task)
    assert not w.evaluate(dict(data,rows=[dict(label=long,detail="x")]),url,task)


def test_identical_single_column_records_require_ordered_proof():
    from fairy import web_skills as ws
    url = "https://public.example/items"
    data = dict(url=url, title="Topic", recipe=["table"], used=[], bound=[], multiple=True,
                rows=[dict(label="#1", detail="echo"), dict(label="#2", detail="echo")],
                tableProof=[["echo"], ["echo"]])
    goal = ws.goal("Topic", None, {}, False)
    body, card, complete = ws.evaluate(data, url, goal)
    assert "多表中选取一张" in body and not complete
    assert card["blocks"][1]["rows"][1:] == [["#1", "echo"], ["#2", "echo"]]
    for bad in ([["echo"], ["different"]], [["echo"], []], [["echo"], ["#2", "echo"]]):
        assert not ws.table_verified(bad, [["#1", "echo"], ["#2", "echo"]])
    assert not ws.table_verified(data["tableProof"], [["#2","echo"], ["#1","echo"]])


def test_larger_tables_share_the_existing_text_budget_and_keep_row_order():
    from fairy import web_skills as ws
    task = ws.goal("Topic", None, {}, False)
    url = "https://public.example/list"
    def read(size):
        detail = "a" * size
        data = dict(url=url, title="Topic", recipe=["table"], used=[], bound=[],
                    rows=[dict(label="item", detail=detail) for _ in range(400)],
                    tableProof=[["item",detail] for _ in range(400)])
        return ws.evaluate(data,url,task)
    body,card,complete = read(1000)
    assert not complete and card["blocks"][-2]["rows"][-1][1] == "a"*1000
    assert not read(1001)


def test_worker_timeout_reaps_unresponsive_process_with_buffered_output(tmp_path, monkeypatch):
    import asyncio
    import sys

    (tmp_path/"node_modules/playwright-core").mkdir(parents=True)
    monkeypatch.setattr(web_search, "_RUNTIME", tmp_path)
    spawn = asyncio.create_subprocess_exec
    children = []

    async def synthetic(*args, **opts):
        # Simulate a hung page worker that keeps its output pipe open.
        assert opts["start_new_session"]
        proc = await spawn(sys.executable, "-c",
            "import os,time,signal;signal.signal(signal.SIGTERM,signal.SIG_IGN);"
            "os.write(1,b'x'*300000);time.sleep(15)", **opts)
        children.append(proc)
        return proc

    async def check():
        try:
            assert await asyncio.wait_for(web_search._worker("page_observer.cjs",{},0.5),5) is None
            assert children[0].returncode is not None
        finally:
            for child in children:
                if child.returncode is None:
                    child.kill()
                await child.communicate()

    monkeypatch.setattr(asyncio,"create_subprocess_exec",synthetic)
    asyncio.run(check())


def test_virtual_table_requires_reverse_proof_and_contiguous_unique_indexes():
    from types import SimpleNamespace
    from fairy import web_skills as w
    url = "https://example.org/list"
    task = w.goal("Topic", None, {}, False)
    proof = dict(count=4, headers=1, order=[2,3,4], cells=[["x","one"],["x","two"],["z","three"]])
    data = dict(url=url,title="Topic",scope="Topic",recipe=["table","index"],used=[],bound=[],
                rows=[dict(label=k, detail=v) for k,v in proof["cells"]], indexProof=proof,
                diagnosis="indexed",reconciled=True)
    body,card,complete = w.evaluate(data,url,task)
    assert not complete and "双向核对 3 条" in body and len(card["destinations"]["items"])==3
    visit = SimpleNamespace(turn={"revision":3},corrected=False,learned=False)
    w.remember(visit,1,data,{},False,task=task)
    assert visit.corrected and [e[0].key for e in visit.trial.events]==["table-index"]
    assert "three" not in str(visit.trial)
    for patch in [dict(order=[2,4,3]),dict(order=[2,2,4]),dict(headers=True),dict(count=3),
                  dict(cells=[["x","one"],["x","other"],["z","three"]]), dict(cells=[])]:
        bad = dict(data,indexProof={**proof,**patch})
        assert not w.evaluate(bad,url,task)
        w.remember(visit,1,bad,{},False,task=task)
        assert not visit.trial.events
    for patch in [dict(complete=True),dict(multiple=True),dict(total=3),dict(indexProof=None),dict(recipe=["index","table"])]:
        assert not w.evaluate(dict(data,**patch),url,task)


def test_excluded_row_preserves_ordered_neighbours_without_teaching_partial_results():
    from types import SimpleNamespace
    from fairy import web_skills as w
    url = "https://example.org/list"
    task = w.goal("Topic", None, {}, False)
    proof = [["x", "one"], ["x", "two"]]
    data = dict(url=url, title="Topic", scope="Topic", recipe=["table"], used=[], bound=[],
                rows=[dict(label=k, detail=v) for k,v in proof], tableProof=proof,
                diagnosis="incomplete", excluded=1)
    result = w.evaluate(data, url, task)
    assert result and "另有 1 行未纳入" in result[0] and not result[2]
    visit = SimpleNamespace(turn={"revision":3}, corrected=False, learned=False)
    w.remember(visit, 1, data, {}, False, task=task)
    assert not visit.trial.events
    for patch in [dict(excluded=True),dict(excluded=0),dict(excluded=-1),dict(total=2),
                  dict(complete=True),dict(diagnosis="unknown_total"),dict(tableProof=proof[::-1])]:
        assert not w.evaluate(dict(data, **patch), url, task)


def test_indexed_recipe_moves_between_origins_and_can_be_forgotten(owner_app, monkeypatch):
    app, client = owner_app
    desktop(client)
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "1")
    calls = []

    async def hits(*args, **kwargs):
        url = f"https://sample{len(calls)}.example/list"
        return web_search.clean({"results": [dict(url=url, title="灯具")]})

    async def keywords(self, topic, **kwargs):
        return "灯具清单"

    async def read(grant, valid, **args):
        goal = args["lesson"]
        assert grant and valid() and not goal["price"]
        calls.append(goal["hints"])
        records = [["甲", f"编号甲号{len(calls)}"], ["甲", "编号乙号"]]
        return dict(catalogue=dict(
            url=args["url"], used=[], bound=[], recipe=["table","index"], title=goal["query"],
            scope=goal["query"], diagnosis="indexed", reused=bool(goal["hints"]),
            rows=[dict(label=a, detail=b) for a,b in records],
            indexProof=dict(count=3, headers=1, order=[2,3], cells=records))), None

    monkeypatch.setattr(ModelRouter, "public_search_keywords", keywords)
    monkeypatch.setattr(web_search, "search", hits)
    monkeypatch.setattr(browser_session, "open_page", read)
    for word in ("灯具", "灯饰"):
        result = send(client, f"联网查{word}清单")
        assert f"编号甲号{len(calls)}" in str(result["dynamic_card"])
    assert calls == [[], [["table","index"]]]
    with app.state.service.db.sessions() as s:
        item, = method_memory.project(s, app.state.read_tools)
        assert item["successes"] == 2
        record, = s.scalars(select(Record).filter_by(scope="method_private"))
        assert not any(token in str(record.payload) for token in ("编号", "example", "灯具"))
    client.post("/v2/cognition/methods/"+item["id"],
                json={"action":"forget","revision":item["revision"]}).raise_for_status()
    send(client, "联网查灯泡清单")
    assert calls == [[], [["table","index"]], []]


def test_spans_are_reconstructed_from_source_rows_and_declared_ranges():
    from fairy import web_skills as w
    url = "https://example.org/list"
    task = w.goal("Section", None, {}, False)
    proof = dict(physical=[["g","a","1"],["b","2"]], spans=[[0,0,2]])
    data = dict(url=url, title="Section", scope="Section", recipe=["table"], used=[], bound=[],
                rows=[dict(label="g",detail="a\n1"),dict(label="g",detail="b\n2")],
                tableProof=[["g","a","1"],["g","b","2"]], spanProof=proof)
    body, _, complete = w.evaluate(data, url, task)
    assert not complete and "跨行" in body
    for change in [dict(spans=[[0,0,3]]),dict(spans=[[0,1,2]]),dict(spans=[[False,0,2]]),
                   dict(spans=[[0,0,2],[0,0,2]]),dict(physical=[["g","a","1"],["b","3"]])]:
        bad = dict(data, spanProof={**proof, **change})
        assert not w.evaluate(bad, url, task)
        assert not w.scoped_table(bad,task)


def test_full_width_section_markers_are_numbered_in_original_order():
    from fairy import web_skills as w
    proof = [["section"], ["x","first"], ["next"], ["x","second"]]
    items = [["#1","section"], ["x","first"], ["#3","next"], ["x","second"]]
    sections = dict(width=2, ordinals=[1,3])
    assert not w.table_verified(proof, items)
    assert w.table_verified(proof, items, sections)
    assert not w.table_verified(proof, items, dict(width=2, ordinals=[1,2]))
    assert not w.table_verified(proof, items[:2]+[["#2","next"]]+items[3:], sections)
