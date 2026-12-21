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
