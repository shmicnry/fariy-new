import asyncio
import json
import httpx
import pytest

from fairy import read_tools
from tests.test_p1 import factory, local, post
from fairy.weather import CityForecasts


def plan(steps, reply="我没有定位能力"):
    response = dict(outcome="answered", escalation_reason="none", reply=reply, read_plan=steps)
    return httpx.Response(200,json={"done":True,"message":{"content":json.dumps(response)}})


def test_local_model_can_select_and_combine_grounded_read_tools(factory, monkeypatch):
    sent, queried = [], []
    def model(r):
        sent.append(json.loads(r.content))
        return plan([dict(tool="conditions",subject=city) for city in ("宜宾","昆明")])
    async def current(self, place):
        queried.append(place)
        return place + "现在是 12°C"
    monkeypatch.setattr(CityForecasts,"current_temperature",current)
    app, client = factory(model)
    words = "昆明和宜宾此刻哪个更冷些呢"
    result = post(client, "turns", {"text":words}, "regular").json()
    assert "昆明现在是" in result["reply"] and "宜宾现在是" in result["reply"]
    assert "定位" not in result["reply"] and result["model_route"]["provider"] == "verified_tools"
    assert "read_plan" in sent[-1]["format"]["properties"]
    call = asyncio.run(app.state.duplex.run_turn(words, "live-read",owner_chat=True,call_only=True,
                                                 routing="local_only",perception_channel="audio"))
    assert "宜宾现在是" in call["reply"] and "定位" not in call["reply"]
    assert len(sent) == 2 and sorted(queried) == ["宜宾","宜宾","昆明","昆明"]


def test_advice_uses_forecast_and_missing_city_only_prompts(factory, monkeypatch):
    queries = []
    async def forecast(self, place, day, count=1):
        queries.append((place,day))
        return f"{place}{day}有阵雨。"
    monkeypatch.setattr(CityForecasts,"reply",forecast)
    _, client = factory(lambda r: plan([dict(tool="conditions",subject="大连")]))
    answer = post(client, "turns", {"text":"明天去大连有必要带伞吗"}, "advice").json()
    assert "阵雨" in answer["reply"]
    assert queries == [("大连","明天")]


@pytest.mark.parametrize("words,subjects",[
    ("说说成都的音乐",["成都"]), ("不要查询北京气温",["北京"]), ("你猜我住在哪",["北京"]),
    ("杭州现在冷吗",["杭州","上海"]), ("给我讲个关于呼和浩特下雨的故事",["呼和浩特"]),
    ("这里冷吗",["我的位置"]), ("把南京天气发给他",["南京"]), ("翻译一下苏州下雨吗",["苏州"]),
])
def test_model_cannot_introduce_authority_or_send_an_unstated_place(words, subjects):
    from types import SimpleNamespace
    async def never(*a):
        raise AssertionError("model-only plan reached forecast")
    tools = SimpleNamespace(current_temperature=never,reply=never)
    result = asyncio.run(read_tools.execute(words, [read_tools.Step(tool="conditions",subject=s)
                                                    for s in subjects], {"weather":"yes"}, tools))
    assert result is None


def test_language_hint_stays_local_and_out_of_the_action_plan(factory):
    captures = []
    def model(r):
        captures.append(json.loads(r.content))
        return plan([],reply="明白了")
    _, client = factory(model)
    post(client, "turns", {"text":"以后我说茗茶阁，指的就是明茶阁"}, "t")
    result = post(client,"turns",{"text":"请说说茗茶阁是什么意思"},"q").json()
    assert result["model_route"]["language_hint"] is True
    body = captures[-1]
    assert "明茶阁" in str(body["messages"]) and "action_plan" not in body["format"]["properties"]
    assert not result.get("reminder") and not result["model_route"]["cloud_used"]


def test_call_definition_uses_corrected_subject_without_rewriting_authority(factory):
    sent = []
    def model(request):
        sent.append(json.loads(request.content))
        return local("蓝色风筝指的是蓝色的风筝。")
    app, client = factory(model)
    post(client, "turns", {"text": "以后我说蓝色风筝，指的是红色风筝"}, "teach")
    question = "藍色風箏是什麼意思？"
    turn = asyncio.run(app.state.duplex.run_turn(
        question, "definition", owner_chat=True, call_only=True, routing="local_only",
        perception_channel="audio", language_hint=("蓝色风筝", "红色风筝")))
    assert turn["text"] == question and sent[0]["messages"][-1]["content"] == question
    assert "红色风筝" in turn["reply"] and "蓝色风筝" not in turn["reply"]
    assert "纠正" in turn["reply"] and turn["model_route"]["language_hint"] is True
    assert not turn["model_route"]["cloud_used"] and not turn.get("reminder")
    assert "只解释" in sent[0]["messages"][0]["content"]
    assert "action_plan" not in sent[0]["format"]["properties"]


def test_definition_drops_contradictions_before_streaming_and_keeps_good_answers(factory):
    bodies = []
    answers = iter(["青石小桥就是木头小桥。", "你说的不是青石小桥。", "青石小桥是用青石砌成的小桥。"])
    def model(request):
        bodies.append(json.loads(request.content))
        return local(next(answers))
    _, client = factory(model)
    post(client, "turns", {"text": "以后我说木头小桥，指的是青石小桥"}, "teach")
    for i in range(3):
        response = post(client, "turns/stream", {"text": "请解释一下木头小桥是什么意思"}, f"q{i}")
        events = [json.loads(line) for line in response.iter_lines()]
        assert not any("preview" in item for item in events) and not bodies[-1]["stream"]
        reply = events[-1]["turn"]["reply"]
        assert "青石小桥" in reply and "木头小桥" not in reply
        if i < 2:
            assert "纠正" in reply
        else:
            assert reply == "青石小桥是用青石砌成的小桥。"


def test_definition_never_turns_model_errors_or_refusals_into_success(factory):
    results = iter([httpx.Response(503), local("我不能解释这个词。", outcome="refused"),
                    local("我需要更多信息。", outcome="needs_cloud", reason="knowledge_gap")])
    _, client = factory(lambda request: next(results))
    post(client, "turns", {"text": "以后我说竹影渡，指的就是青石小桥"}, "teach")
    question = {"text": "竹影渡是什么意思", "routing": "cloud_assist"}
    failure = post(client, "turns", question, "failed").json()
    assert failure["status"] == "failed" and failure["error"]
    assert post(client, "turns", question, "refusal").json()["reply"] == "我不能解释这个词。"
    more = post(client, "turns", question, "cloud").json()
    assert more["reply"] == "我需要更多信息。" and more["model_route"]["cloud_skip_reason"] == "local_only"


def test_definition_requires_exact_ordinary_nonsensitive_subject(factory):
    sent = []
    def model(request):
        sent.append(json.loads(request.content))
        return local("这是普通对话。")
    _, client = factory(model)
    post(client, "turns", {"text": "以后我说水晶茶杯，指的是青石小桥"}, "teach")
    for i, text in enumerate(("水晶茶杯的花纹是什么意思", "说说水晶茶杯", "不要解释水晶茶杯是什么意思")):
        result = post(client, "turns", {"text": text}, f"other{i}").json()
        assert result["reply"] == "这是普通对话。"
        assert "只解释" not in sent[-1]["messages"][0]["content"]
    post(client, "turns", {"text": "以后我说水晶沙漏，指的是松塔公寓"}, "sensitive")
    profile = client.get("/v2/cognition/language").json()
    pending = next(c for c in profile["corrections"] if c["status"] == "pending")
    client.post("/v2/cognition/language", json={"action":"confirm", "id":pending["id"],
                                               "revision":profile["revision"]}).raise_for_status()
    result = post(client, "turns", {"text": "水晶沙漏是什么意思"}, "sensitive-read").json()
    assert result["reply"] == "这是普通对话。"
    assert "松塔公寓" not in str(sent[-1]["messages"])


def test_teaching_does_not_persist_phrase_in_original_chat_and_protects_replay(factory):
    _, client = factory()
    msg = dict(text="以后我说竹影渡，指的是竹影渡内部项目")
    first = post(client, "turns", msg,"a").json()
    assert first["text"] == "管理语言习惯" and "确认" in first["reply"]
    assert post(client,"turns",msg,"a").json()["id"] == first["id"]
    assert post(client,"turns",dict(text="以后我说竹影渡，指的是另一处"),"a").status_code == 409



def test_learned_public_place_also_works_in_typed_queries(factory, monkeypatch):
    queried = []
    async def current(self, place):
        queried.append(place)
        return place + "现在是 18°C"
    monkeypatch.setattr(CityForecasts, "current_temperature", current)
    _, client = factory(lambda r: plan([]))
    post(client, "turns", {"text": "以后我说溪畔岛，指的就是宜宾"}, "teach")
    result = post(client, "turns", {"text": "溪畔岛现在多少度"}, "query").json()
    assert "宜宾现在是" in result["reply"] and result["model_route"]["language_hint"]
    post(client, "turns", {"text": "忘掉溪畔岛这个纠正"}, "forget")
    post(client, "turns", {"text": "溪畔岛现在多少度"}, "after")
    assert queried == ["宜宾"]


def test_disputed_call_uses_capabilities_without_text_receipts(factory):
    sent = []
    def model(r):
        sent.append(json.loads(r.content))
        return plan([], reply="我先核实一下。")
    app, _ = factory(model)
    call = asyncio.run(app.state.duplex.run_turn("你再仔细想想呢", "live-review", owner_chat=True,
                                                call_only=True, routing="local_only", perception_channel="audio"))
    assert call["model_route"]["review_level"] == "recheck"
    assert "last_receipt" not in str(sent[0]["messages"])


def test_queued_call_drops_hint_after_owner_forgets(factory):
    sent = []
    def model(r):
        sent.append(json.loads(r.content))
        return plan([])
    app, client = factory(model)
    post(client, "turns", {"text": "以后我说茗茶阁，指的就是明茶阁"}, "teach")
    post(client, "turns", {"text": "忘掉茗茶阁这个纠正"}, "forget")
    turn = asyncio.run(app.state.duplex.run_turn("茗茶阁是什么意思", "late", owner_chat=True, call_only=True,
                                                routing="local_only", perception_channel="audio",
                                                language_hint=("茗茶阁", "明茶阁")))
    assert not turn["model_route"].get("language_hint")
    assert sent and "明茶阁" not in str(sent[-1]["messages"])


def test_cancelled_teaching_does_not_strand_owner_turn(factory, monkeypatch):
    import threading
    from fairy import language_dialogue
    app, client = factory()
    started, resume = threading.Event(), threading.Event()
    original = language_dialogue.manage
    def waiting(*args):
        started.set()
        assert resume.wait(timeout=4)
        return original(*args)
    monkeypatch.setattr(language_dialogue, "manage", waiting)
    words = "以后我说轻蓝，指的就是青蓝"
    async def run():
        task = asyncio.create_task(app.state.duplex.run_turn(words, "slow", owner_chat=True))
        try:
            assert await asyncio.to_thread(started.wait, 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            resume.set()
    asyncio.run(run())
    first = post(client, "turns", {"text": words}, "slow").json()
    assert first["status"] == "completed" and "记住" in first["reply"]
    assert post(client, "turns", {"text":"忘掉轻蓝这个纠正"}, "next").status_code == 200


def test_traditional_negation_also_protects_model_read_tool():
    assert not read_tools.eligible("別查北京的天氣")
