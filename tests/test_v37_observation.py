import asyncio
import json
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import select

from fairy import chat_search, method_memory, page_evidence, web_search
from fairy.browser_read import Visit
from fairy.store import Record
from tests.test_dialogue_continuity import chat
from tests.test_p1 import factory


def test_wrong_day_is_never_a_source(monkeypatch):
    monkeypatch.setattr(chat_search.web_search, 'read_page', lambda u: '2027-04-02 甲馆 展览 30元')
    hits = [dict(url='https://example.org/list?t=2027-04-01')]
    reply, used, verified = asyncio.run(chat_search.verify_price(hits, '甲馆 展览', date(2027, 4, 2)))
    assert not used and not verified and '30元' not in reply


DAY = date(2027, 4, 2)
URL = 'https://events.example/list?when=2027-04-01&size=2'
TARGET = URL.replace('04-01', '04-02')


def frame(**overrides):
    return dict(dict(title='春季展览', fields=['甲馆', '乙厅', '2027-04-02'],
                     rows=['09:15 甲馆 乙厅\n免单满减券\n￥\n66\n起\n查看', '12:00 展览 70元'],
                     stable=True, key='parameter', url=TARGET), **overrides)


def test_extracts_separate_visible_options():
    assert page_evidence.extract(frame(), '甲馆 乙厅 展览', DAY) == ['09:15 66元起', '12:00 70元']


@pytest.mark.parametrize('change', [
    dict(fields=['乙厅', '甲馆', '2027-04-02']), dict(busy=True), dict(stable=False),
    dict(title='另一个主题'), dict(fields=['甲馆','乙厅','2027-04-01','2027-04-02']),
    dict(rows=['04月01日 08:00 ￥900']), dict(rows=['日历 04-02 ￥90']), dict(rows=['09:00 ￥20 ￥30']),
    dict(rows=['最高优惠 09:00 ￥12']), dict(rows=['09:00 ￥1,200']), dict(blocked=True),
    dict(rows=['2026年4月2日 12:00 ¥23']), dict(title='2026年4月2日 展览')])
def test_counter_evidence(change):
    assert not page_evidence.extract(frame(**change), '甲馆 乙厅 展览', DAY)


@pytest.mark.parametrize('url', [URL+'&to=2027-04-03', URL+'&when=today', URL.replace('when=', 'when=id-'),
                                 URL.replace('-04-', '%2D04%2D')])
def test_never_guess_which_field(url):
    assert page_evidence.destination(url, DAY) is None


def test_rank_transfer_and_forgetting(chat, monkeypatch):
    send = chat[0]
    service = send.app.state.service
    calls = []
    async def read(**request):
        calls.append(request)
        if len(calls)==4:
            return dict(blocked=True)
        return dict(attempts=[frame(key=key, url=request['corrected'], stable=key=='parameter')
                              for key in request['methods']])
    monkeypatch.setattr(web_search,'rendered_page', read)
    for i in range(4):
        turn = service.start_turn("查一下展览价格", str(uuid4()),owner_chat=True)
        visit = Visit(service,turn)
        hits = [dict(url=URL.replace('events', 'source'+str(i)))]
        reply, used, verified = asyncio.run(chat_search.verify_price(hits,'甲馆 乙厅 展览',DAY,visit))
        if i<3:
            assert verified and used==[0] and '66元起' in reply and '04-02' in hits[0]['url']
            assert visit.learned == (i>=2)
        else:
            assert not verified and not used and not visit.trial.events
        service.finish_turn(turn["id"],text=reply,method_trial=visit.trial)
    assert calls[2]['methods']==['parameter']
    with service.db.tx() as s:
        rows = list(s.scalars(select(Record).filter_by(scope='method_private')))
        assert len(rows)==2
        assert not any('example' in r.payload or '甲馆' in r.payload or '66元' in r.payload for r in rows)
        assert any(item['state']=='已暂停' for item in method_memory.project(s,send.app.state.read_tools))
        service.bump_policy(s,suppress=[json.loads(rows[0].payload)['events'][0][0]])
    with service.db.sessions() as s:
        assert not any(item['state']=='已暂停' for item in method_memory.project(s,send.app.state.read_tools))


def test_iso_day_is_retained_in_query(chat, monkeypatch):
    send, _, _, queries = chat
    monkeypatch.setattr(web_search,'read_page', lambda url: '2027年4月2日 展览门票 50元')
    result=send("帮我查一下2027年4月2日展览门票价格")
    assert '2027-04-02' in queries[0] and '50元' in result['reply']


def test_rejects_reversed_offer_and_non_matching_field():
    assert not page_evidence.extract(frame(rows=["乙厅 → 甲馆 09:05 50元"]), "甲馆 乙厅 展览", DAY)
    assert not page_evidence.extract(frame(fields=["甲馆","乙厅","2027-04-02"], rows=["09:05 ￥60-90"]), "甲馆 乙厅 展览", DAY)


def test_guards_loaded_during_authority_change(chat,monkeypatch):
    send = chat[0]
    service = send.app.state.service
    async def read(**request):
        monkeypatch.delenv("FAIRY_SEARXNG_PORT")
        return {"attempts":[frame()]}
    monkeypatch.setattr(web_search,'rendered_page', read)
    visit=Visit(service,service.start_turn("查一下展览价格",str(uuid4()),owner_chat=True))
    assert not asyncio.run(visit.read({0:URL},'甲馆 乙厅 展览',DAY))
    assert not visit.trial.events


def test_fallback_to_another_public_source(chat,monkeypatch):
    send = chat[0]
    service=send.app.state.service
    visited=[]
    async def read(**request):
        visited.append(request['url'])
        if request['url']==URL:
            return {"attempts":[frame()]}
        return {"blocked":True}
    monkeypatch.setattr(web_search,'rendered_page', read)
    visit=Visit(service,service.start_turn("查一下展览价格",str(uuid4()),owner_chat=True))
    hits=[dict(url=URL.replace('events',h)) for h in ['first','second','events']]
    reply, used, verified=asyncio.run(chat_search.verify_price(hits,'甲馆 乙厅 展览',DAY,visit))
    assert used==[2] and verified and '66元起' in reply and len(visited)==3 and visit.blocked
    assert len(visit.trial.events)==1


def test_manual_observation_replay_keeps_lower_bounds_distinct():
    # Transcribed data, not a live success. Calendar, coupon and multiple result groups coexist.
    observed = frame(title="合肥到鄂尔多斯机票查询", fields=["合肥(HFE)","鄂尔多斯(DSN)","2026-12-21"],
                     rows=["12-22 周二 ¥300", "09:05 新桥国际机场 11:05 伊金霍洛机场\n接送机最高60元满减券\n¥\n610\n起",
                           "14:15 新桥机场 16:20 伊金霍洛机场T2 ¥890 起",
                           "07:30 中转9小时5分 20:50 ¥400 起"])
    assert page_evidence.extract(observed, "合肥 鄂尔多斯 机票", date(2026,12,21)) == [
        "09:05–11:05 610元起", "14:15–16:20 890元起", "07:30–20:50 400元起"]


def test_never_correct_dates_inside_private_or_ambiguous_parameters():
    assert page_evidence.destination(URL+"&token=secret", DAY) is None
    assert page_evidence.destination(URL+"&until=2027%2D04%2D03", DAY) is None


def test_hidden_control_does_not_override_a_conflicting_title():
    assert not page_evidence.extract(frame(title="乙厅至甲馆 展览"),"甲馆 乙厅 展览",DAY)


def test_filter_buckets_are_not_results():
    f = frame(rows=['06:00-11:59\n¥8','下午（12:00-17:59)\n¥99','13:10 西门 16:00 南门 ¥100 起'])
    assert page_evidence.extract(f,'甲馆 乙厅 展览',DAY)==['13:10–16:00 100元起']


def test_handoff_binding_and_permission(owner_app):
    from fairy import browser_session
    from tests.test_chat_douyin import desktop
    app, client = owner_app
    service=app.state.service
    assert browser_session.authorization(service) is None
    desktop(client)
    grant=browser_session.authorization(service)
    assert grant is not None
    with service.db.tx() as s:
        service.db.add(s,'owner','home_desktop_control',{},status='paused')
    assert browser_session.authorization(service) is None


@pytest.mark.parametrize("action",["继续核实网页","结束网页核实","撤销授权"])
def test_owner_chat_handoff_once(owner_app,monkeypatch,action):
    from fairy import browser_session
    from fairy.models import ModelRouter
    from tests.test_chat_douyin import desktop, send
    app,client=owner_app
    desktop(client)
    monkeypatch.setenv("FAIRY_SEARXNG_PORT","1")

    class Window:
        url=TARGET
        expires=float('inf')
        grant=browser_session.authorization(app.state.service)
        closed=False
        reads=0

        async def exchange(self, cmd,valid):
            assert cmd=="resume" and valid()
            self.reads+=1
            return {"attempts":[frame(key="resume")]}

        def close(self):
            self.closed=True

    window=Window()
    async def open_window(grant,valid,**request):
        assert valid() and request['corrected']==TARGET
        return dict(blocked=True,gate="verification"),window

    async def hits(*args,**kwargs):
        return web_search.clean({"results":[{"url":URL}]})
    async def keywords(*args,**kwargs):
        return "甲馆 乙厅 展览"

    monkeypatch.setattr(browser_session,"open_page",open_window)
    monkeypatch.setattr(web_search,"search",hits)
    monkeypatch.setattr(ModelRouter,"public_search_keywords",keywords)
    result=send(client,"查一下甲馆乙厅展览价格，2027年4月2日",stream=True)
    assert result["model_route"]["browser_gate"]=="verification" and not window.closed
    assert "继续核实网页" in result["reply"] and "66元" not in result["reply"]
    history = client.get("/v2/sessions/legacy/messages").raise_for_status().json()
    assert any(r.get("browser_gate")=="verification" and r["role"]=="assistant" for r in history)
    assert not any(r.get("browser_gate") for r in history if r["role"]=="user")
    if action=="撤销授权":
        with app.state.service.db.tx() as s:
            app.state.service.db.add(s,'owner','home_desktop_control',{},status='paused')
    answer=send(client,"继续核实网页" if action=="撤销授权" else action,stream=True)
    assert window.closed and window.reads==int(action=="继续核实网页")
    assert ("66元起" in answer["reply"])==(action=="继续核实网页")
    assert "66元" not in send(client,"继续核实网页",stream=True)["reply"]


def test_resumed_article_only_summarizes_public_excerpt(owner_app, monkeypatch):
    from fairy import browser_session
    from tests.test_chat_douyin import desktop

    app, client = owner_app
    desktop(client)
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "1")
    service = app.state.service
    earlier = service.start_turn("搜索甲馆展览", str(uuid4()), owner_chat=True)
    service.finish_turn(earlier["id"], text="需要验证",metadata=dict(
        provider="searxng", public_terms="甲馆 展览", price_query=False, query_day=None,
        browser_gate="verification", decision=dict(kind="search",state="partial",steps=["desktop"],
                                                   fallback=False, learned=False, continued=False)))
    turn = service.start_turn("继续核实网页",str(uuid4()),owner_chat=True)

    class Router:
        async def summarize_search(self, terms, pages):
            assert terms=="甲馆 展览" and pages==[{"title":"公开正文","snippet":"甲馆 展览 正文"}]
            return "核实公开内容",[0]

    async def resume(service, id, valid, cancel):
        assert valid() and not cancel and id==earlier["id"]
        return dict(url=TARGET,stable=True,excerpt="甲馆 展览 正文",body="无关内容")
    monkeypatch.setattr(browser_session,"resume",resume)
    (answer,meta),refs=asyncio.run(chat_search.resume_browser(service,turn,Visit(service,turn),Router(),False))
    assert earlier["id"] in refs and "核实公开内容" in answer and "无关内容" not in answer
    assert meta["decision"]["state"]=="verified"


def test_verified_comparison_recast_history_and_plain_text(owner_app, monkeypatch):
    from fairy.models import ModelRouter
    from tests.test_chat_douyin import send
    from fairy import dynamic_cards
    app, client = owner_app
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "1")

    async def hits(*args, **kwargs):
        return web_search.clean({"results": [{"url": URL}]})

    async def keywords(*args, **kwargs):
        return "甲馆 乙厅 展览"

    async def read(**request):
        return dict(attempts=[frame(rows=["AB123 09:15 10:30 ￥66起", "12:00 70元"])])

    monkeypatch.setattr(ModelRouter, "public_search_keywords", keywords)
    monkeypatch.setattr(web_search, "search", hits)
    monkeypatch.setattr(web_search, "rendered_page", read)
    turn = send(client, "查一下甲馆乙厅展览价格，2027年4月2日", stream=True)
    assert "66元起" in turn["reply"]
    card = turn["dynamic_card"]
    assert card["family"] == "offers" and card["title"] == "甲馆 · 乙厅 · 展览"
    assert card["blocks"][0]["rows"][1:] == [["AB123\n09:15–10:30", "66元起"], ["12:00", "70元"]]
    assert "4月2日" in card["blocks"][0]["title"] and "events.example" in card["blocks"][1]["text"]
    assert "https:" not in json.dumps(card)
    again = send(client, "整理下，用卡片形式发我", stream=True)
    assert again["reply"] == turn["reply"] and again["dynamic_card"] == card
    with app.state.service.db.tx() as s:
        row = s.get(Record, turn["id"])
        payload = json.loads(row.payload)
        del payload["dynamic_card"]
        row.payload = json.dumps(payload)
        for words in ["只用文字", "不要卡片"]:
            data = dict(payload, text=words)
            dynamic_cards.attach(s, data)
            assert "dynamic_card" not in data
    history = client.get("/v2/sessions/legacy/messages").raise_for_status().json()
    old = next(m for m in history if m["turn_id"] == turn["id"] and m["role"] == "assistant")
    assert old["content"] == turn["reply"] and old["dynamic_card"]["blocks"] == card["blocks"]
    from tests.test_dynamic_cards import feedback
    assert "feedback" in old["dynamic_card"]["actions"]
    assert feedback(client, turn, "compact").status_code == 200
    assert not any(m.get("dynamic_card") for m in history if m["role"] == "user")


def test_public_alternative_requires_matching_live_conditions(owner_app, monkeypatch):
    from fairy.models import ModelRouter
    from tests.test_chat_douyin import send
    app, client = owner_app
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "1")
    alt = URL.replace("events", "compare")
    actual = TARGET.replace("events", "compare")
    option = frame(url=actual, rows=[], stable=False)

    async def hits(*args, **kwargs):
        return web_search.clean({"results": [{"url": alt}, {"url": URL}]})

    async def keywords(*args, **kwargs):
        return "甲馆 乙厅 展览"

    async def read(**request):
        return dict(attempts=[option if request["url"] == alt else frame()])

    monkeypatch.setattr(ModelRouter, "public_search_keywords", keywords)
    monkeypatch.setattr(web_search, "search", hits)
    monkeypatch.setattr(web_search, "rendered_page", read)
    query = "查一下甲馆乙厅展览价格，2027年4月2日"
    turn = send(client, query, stream=True)
    assert "来源：[events.example]" in turn["reply"]
    assert f"比价（未核价）：[compare.example]({actual})" in turn["reply"]
    assert alt not in turn["reply"]
    assert "compare.example" not in json.dumps(turn["dynamic_card"])
    again = send(client, "整理成卡片", stream=True)
    assert again["reply"] == turn["reply"] and again["dynamic_card"] == turn["dynamic_card"]
    for change in (dict(fields=["甲馆","乙厅","2027-04-03"]), dict(title="乙厅至甲馆 展览"),
                   dict(url=alt), dict(busy=True), dict(blocked=True)):
        option = frame(url=actual, rows=[], stable=False) | change
        assert "compare.example" not in send(client, query, stream=True)["reply"]


def test_general_card_composition_and_legacy_prices():
    from fairy import card_layout, dynamic_cards
    body = ("2026-12-19 甲地到乙地通行票，example.org 显示 G3107 18:00–18:39 "
            "普通 45 元、一档 71 元、特级 140 元；G219 18:11–18:50 普通 46 元、一档 72 元、特级 141 元。"
            "这是查询时页面标注的价格，结算价可能变化。")
    card = dynamic_cards.legacy_comparison(body, "2026-12-19T12:01:00+00:00")
    assert card["title"] == "甲地到乙地通行票" and card["family"] == "comparison"
    assert "未核实" in card["blocks"][0]["text"] and "已过" in card["blocks"][0]["text"]
    assert len(card["blocks"]) == 3 and card["blocks"][1]["rows"][1:] == [["普通","45元"],["一档","71元"],["特级","140元"]]
    assert card["blocks"][2]["rows"][-1] == ["特级","141元"]
    assert "example.org" not in str(card) and "feedback" not in card["actions"]
    for change in ["普通 45 元、45 元", "特级 14 到 20 元", "普通 45 元、普通 8 元"]:
        assert dynamic_cards.legacy_comparison(body.replace("普通 45 元", change), None) is None
    for topic in ("订阅规格", "镜头对照", "菜园实验"):
        answer = topic + "\n# 方案甲\n大小：中\n数量：2\n# 方案乙\n大小：大\n数量：3"
        card = card_layout.build("", answer, {"provider":"ollama"})
        assert card["family"] == "comparison" and card["title"] == topic
        assert card["blocks"][1]["rows"][-1] == ["数量","3"]
    assert card_layout.build("", "2026-12-19 " + "内容很多" * 35, {}, force=False) is None


def test_multiple_labelled_values_stay_with_one_item():
    from fairy import dynamic_cards
    group = frame(rows=["X108 09:00 10:12\n基础 ¥51\n进阶 ¥72起", "X109 13:01 14:01 基础 31元、进阶 92元"])
    items = page_evidence.extract(group, "甲馆 乙厅 展览", DAY)
    assert len(items) == 2 and "进阶 72元起" in items[0] and "进阶 92元" in items[1]
    card = dynamic_cards.offer_card("甲馆 乙厅 展览", DAY, [("events.example","、".join(items))])
    assert card["family"] == "comparison" and "X108" in card["blocks"][1]["title"]
    assert card["blocks"][1]["rows"][2] == ["进阶","72元起"]
    assert not page_evidence.extract(frame(rows=["X109 13:01 14:01 ¥90 ¥91"]),"甲馆 乙厅 展览",DAY)


def test_implicit_public_price_binds_date_before_search(owner_app, monkeypatch):
    from fairy.models import ModelRouter
    from tests.test_chat_douyin import send
    app, client = owner_app
    monkeypatch.setenv("FAIRY_SEARXNG_PORT","1")
    called=[]
    async def keywords(self, topic, **kw):
        assert topic == "甲馆到乙厅展览票"
        return "甲馆 乙厅 展览票"
    async def hits(query,*args,**kw):
        called.append(query)
        return web_search.clean({"results":[]})
    monkeypatch.setattr(ModelRouter, "public_search_keywords", keywords)
    monkeypatch.setattr(web_search, "search", hits)
    question = send(client, "甲馆到乙厅展览票价格")
    assert "哪一天" in question["reply"] and not called
    answer = send(client, "2027年4月2日")
    assert called == ["甲馆 乙厅 展览票 2027-04-02 价格"]
    assert answer["model_route"]["decision"]["continued"] and "未核实" in answer["reply"]
    assert not answer.get("dynamic_card")
    for phrase in ["不要联网查甲馆到乙厅展览票价格", "我的私人票价格", "甲馆到乙厅展览票价格，不要联网"]:
        send(client, phrase)
    assert len(called) == 1


def test_only_future_start_times_can_be_quoted_today():
    from datetime import datetime
    now = datetime(2027, 4, 2, 12, 5)
    rows = ["K78 11:50 14:00 ¥32", "Z125 12:10 13:05 ¥48", "XA803 12:05 ¥16"]
    assert page_evidence.extract(frame(rows=rows), "甲馆 乙厅 展览", DAY, now=now) == ["Z125 12:10–13:05 48元"]
    assert not page_evidence.extract(frame(rows=rows), "甲馆 乙厅 展览", DAY, now=datetime(2027, 4, 3))


def test_legacy_group_is_read_only_and_does_not_leak_into_user_message(owner_app):
    app, client = owner_app
    service = app.state.service
    text = "2026-12-19 甲馆展览，events.example 显示 S123 09:00 标准 12 元、升级 24 元；S124 11:00 标准 20 元、升级 32 元。结算价可能变化。"
    turn = service.start_turn("查展览", str(uuid4()), owner_chat=True)
    service.finish_turn(turn["id"], text=text, metadata={"provider":"ollama","local_outcome":"answered"})
    with service.db.tx() as s:
        r = s.get(Record,turn["id"])
        data=json.loads(r.payload)
        data["dynamic_card"] = dict(family="general", blocks=[dict(kind="timeline",items=[text])])
        r.payload=json.dumps(data)
    history = client.get("/v2/sessions/legacy/messages").raise_for_status().json()
    answer = next(m for m in history if m["turn_id"]==turn["id"] and m["role"]=="assistant")
    assert answer["content"]==text and answer["dynamic_card"]["family"]=="comparison"
    assert "未核实" in answer["dynamic_card"]["blocks"][0]["text"]
    from tests.test_dynamic_cards import feedback
    assert "feedback" in answer["dynamic_card"]["actions"]
    revision = answer["dynamic_card"]["revision"]
    for action in ["save","compact","expanded","auto","optimize","undo"]:
        result = feedback(client, turn, action, revision).raise_for_status().json()
        revision = result["revision"]
        latest = client.get("/v2/sessions/legacy/messages").raise_for_status().json()
        message = next(m for m in latest if m["role"]=="assistant" and m["turn_id"]==turn["id"])
        assert message["content"]==text and message["dynamic_card"]["revision"]==revision
        if action in ("compact", "expanded"):
            assert message["dynamic_card"]["style"]==action
    assert feedback(client, turn, "compact",0).status_code==409
    with service.db.sessions() as s:
        assert json.loads(s.get(Record,turn["id"]).payload)["dynamic_card"]["family"]=="general"


def test_group_repair_keeps_source_order_units_and_qualifiers():
    from fairy.card_layout import Grouping, bind_groups
    body = "两组实验：甲组光照3小时，浇水2次；乙组光照6小时，浇水4次。"
    hint = Grouping(title="两组实验", groups=[
        dict(name=k, fields=[dict(label="光照",value=hours),dict(label="浇水",value=count)])
        for k,hours,count in [("甲组","3小时","2次"),("乙组","6小时","4次")]])
    assert bind_groups(body,hint)["blocks"][1]["rows"][1] == ["光照","6小时"]
    for bad in [body+"尚未证实",body.replace("3小时","6小时"),body.replace("乙组","丙组"),body.replace("浇水","禁止浇水")]:
        assert not bind_groups(bad,hint)
    inline = "原文标题：# 两组实验 # 甲组：光照3小时，浇水2次 # 乙组：光照6小时，浇水4次"
    assert bind_groups(inline,hint)["title"] == "原文标题：# 两组实验"
    hint.groups.reverse()
    assert not bind_groups(body,hint)


def test_repair_by_local_model_is_a_layout_only(factory):
    import httpx
    from tests.test_dynamic_cards import model_reply, post
    reply = "两组：甲组光照3小时，乙组光照6小时。"
    requests = []
    def respond(req):
        payload = json.loads(req.content)
        if "groups" not in payload["format"]["properties"]:
            return model_reply(reply, "text")
        requests.append(payload["messages"][-1]["content"])
        data = dict(title="两组", groups=[dict(name=k, fields=[dict(label="光照",value=v)])
                                        for k,v in [("甲组","3小时"),("乙组","6小时")]])
        return httpx.Response(200,json=dict(done=True,message=dict(content=json.dumps(data))))
    _,client = factory(respond)
    turn = post(client,"turns",{"text":"把甲组光照3小时和乙组光照6小时整理成对照卡片"}).json()
    assert requests == [reply] and turn["reply"] == reply
    assert turn["dynamic_card"]["family"] == "comparison"


def test_price_search_filters_reverse_and_diversifies_sources(monkeypatch):
    titles=["乙馆到甲馆","乙馆到甲馆","甲馆到乙馆","甲馆到乙馆","甲馆到乙馆","甲馆到乙馆"]
    async def search(*args,**kwargs):
        return dict(results=[dict(title=t,url=f"https://{h}.example/{i}") for i,(t,h) in enumerate(zip(titles,"abcccd"))],partial=False)
    async def check(hits, *args, **kwargs):
        assert [h["url"] for h in hits]==["https://c.example/2","https://c.example/3","https://d.example/5"]
        return "未核实到匹配的报价。",[],False
    monkeypatch.setattr(web_search,"search",search)
    monkeypatch.setattr(chat_search,"verify_price",check)
    class Router:
        transport=None
    body,route=asyncio.run(chat_search.search_reply("查询",Router(),price_terms="甲馆 乙馆 通票",day=DAY))
    assert "不能据此判断无票" in body and route["decision"]["state"]=="partial"


def timetable_data():
    return dict(address="https://kyfw.12306.cn/otn/leftTicket/init?linktypeid=dc&fs=甲地,AAA&ts=乙地,BBB&date=2027-04-02&flag=N,N,Y",
                summary="甲地 --> 乙地（4月2日  周五）共计24个车次",
                rows=[[[f"G{i}\n复\n甲地东\n乙地\n12:15\n13:00\n00:45\n当日到达",""],
                       ["有", f"G{i}次列车，二等座票价33.5元，余票有"], ["有",""]] for i in range(1,25)])


def test_timetable_evidence():
    from fairy import timetable
    assert timetable.stations("甲地 乙地 高铁票") == timetable.stations("甲地到乙地高铁票") == ("甲地","乙地")
    assert not timetable.stations("甲地 乙地 机票")
    names = ("甲地", "乙地")
    data = timetable_data()
    reply, card = timetable.parse(data, names, DAY)
    assert "部分席别价格未核实" in reply and "G24" in reply and "33.5元" in reply
    assert not timetable.parse(data, names[::-1], DAY)
    assert not timetable.parse(data, names, DAY.replace(day=1))
    assert not timetable.parse(dict(data, rows=data["rows"][:2]), names, DAY)
    assert not timetable.parse(dict(data, address=data["address"]+"&date=2027-04-01"), names, DAY)
    data["rows"][0][1][1]="G21次列车，商务座票价888元，余票有"
    assert not timetable.parse(data, names, DAY)


def test_timetable_catalog(owner_app, monkeypatch):
    from fairy import browser_session
    from fairy.models import ModelRouter
    from tests.test_chat_douyin import desktop, send
    _, client = owner_app
    desktop(client)
    monkeypatch.setenv("FAIRY_SEARXNG_PORT","1")

    async def keywords(self, topic, **kw):
        return "甲地 乙地 高铁票"

    async def read(grant, valid, **kw):
        assert grant and valid() and kw["timetable"] == dict(stations=("甲地","乙地"),day="2027-04-02")
        return timetable_data(), None

    monkeypatch.setattr(ModelRouter, "public_search_keywords", keywords)
    monkeypatch.setattr(browser_session, "open_page", read)
    assert "哪一天" in send(client, "甲地到乙地高铁票价格")["reply"]
    answer = send(client, "2027年4月2日")
    assert answer["model_route"]["decision"]["state"] == "verified"
    assert answer["model_route"]["decision"]["continued"]
    card = answer["dynamic_card"]
    assert card["family"] == "catalog" and "feedback" in card["actions"]
    assert [len(b["rows"])-1 for b in card["blocks"] if b["kind"] == "table"] == [19,5]
    again = send(client, "整理成卡片")
    assert again["dynamic_card"]["blocks"] == card["blocks"] and "date=2027-04-02" in again["reply"]
