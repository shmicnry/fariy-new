"""Personal evidence ranks entities, never commands."""
import time

import pytest

from fairy import language_terms as terms, understanding as intent


def entry(heard, correct, domain="general", status="active"):
    return dict(id="word", heard=heard, correct=correct, domain=domain, status=status, confirmations=1)


@pytest.mark.parametrize("phrase,place", [
    ("请问呼和好特此刻多少度", "呼和浩特"), ("乌鲁木其的天气", "乌鲁木齐"),
    ("我想知道佳木斯现在的气温", "佳木斯"), ("齐齐哈耳当前的气温多少", "齐齐哈尔"),
    ("景德镇的天气怎么样", "景德镇"), ("牡丹江今天气温怎么样", "牡丹江"),
])
def test_city_lookup_offline(phrase, place):
    assert intent.spoken_city(phrase, None)[0] == place


def test_unknown_and_collision_cannot_pick_a_city():
    assert intent.spoken_city("某条街十八号的天气", None) is None
    assert intent.spoken_city("陌生名字的气温是多少", None)[0] is None
    assert terms.place("宜春") == "宜春"
    assert terms.place("伊春") == "伊春"
    assert terms.place("衣春") is None
    assert terms.place("俄罗斯") is None
    assert terms.place("我在开会") is None
    assert intent.spoken_city("换个话题", (time.monotonic()+60, ("今天",1,True))) is None


def test_scope_conflict_forget_and_short_ambiguity():
    data = [entry("松塔计划", "松獭计划", "project")]
    assert terms.resolve("松塔计划", "project", data).value == "松獭计划"
    assert terms.resolve("松塔计划", "book", data).value is None
    assert terms.resolve("松塔计划", "project", []).value is None
    assert not terms.resolve("松塔计划", "project", [entry("松塔计划","松獭计划","project","pending")]).value
    data.append(entry("松塔计划","松踏计划","project"))
    assert not terms.resolve("松塔计划", "project", data).value
    assert terms.resolve("青杉故事", "book", [entry("青山故事","青衫故事","book")]).value == "青衫故事"
    assert not terms.resolve("青衫故事", "book", [entry("青山故事","青衫故事","book")]).value


def test_no_alias_substitution_in_controls_or_raw_history():
    data = [entry("冰岛","挂断"),entry("星环","星寰")]
    for phrase in ("我要挂断", "给星环发消息", "打开星环", "帮我查星环的地址", "把星环发给小明",
                   "别提醒星环", "星环的密码", "今天怎么定位", "我不想查星环", "你能看到冰岛吗"):
        assert terms.hint(phrase, data) is None, phrase
    assert terms.hint("星环是什么意思", data) == ("星环", "星寰")
    assert terms.hint("介绍一下《星环》这本书", [entry("星环","新寰","book")]) == ("星环","新寰")


@pytest.mark.parametrize("words", [
    "别查杭州现在气温", "不要查杭州的天气", "转述杭州天气", "帮我给北京发消息", "打开北京天气",
    "如果要查齐齐哈尔气温", "翻译一下北京气温", "告诉他洛阳天气", "我手机的温度是多少",
])
def test_negative_and_quoted_requests_are_not_tool_invocations(words):
    assert not intent.spoken_city(words, None)



def test_recheck_does_not_background_allow_nonlocal_or_unsupported_city():
    assert not intent.city_slot("我在休息", None)
    assert not intent.spoken_city("好吧", (time.monotonic()+60,("今天",1,True)))


def test_unknown_place_waits_for_owner_even_without_explicit_temperature_word():
    assert intent.spoken_city("溪畔岛现在多少度", None) == (None, ("今天", 1, True))
    for phrase in ("烤箱现在多少度", "手机现在几度", "热水现在多少度", "酒精现在几度", "空调现在多少度"):
        assert intent.spoken_city(phrase, None) is None


def test_spoken_term_is_independent_of_camera_but_visual_reference_is_not():
    assert terms.term_question("云海潮是什么意思")
    assert terms.term_question("请说说「云海潮」是什么意思")
    for phrase in ("这个词是什么意思", "前面这几个字怎么读", "瓶身上面是什么意思",
                   "眼前是什么", "请帮我看看标签", "手里拿的卡片是什么意思"):
        assert not terms.term_question(phrase)


def test_disputed_spoken_place_cannot_fall_through_to_public_homophone():
    pending = [entry("齊齊哈耳", name, "place", status="pending") for name in ("齐齐哈尔", "哈尔滨")]
    assert terms.place("齐齐哈耳", pending) is None
    assert terms.place("齐齐哈耳", [entry("齊齊哈耳", "哈尔滨", "place")]) == "哈尔滨"
    assert terms.place("齐齐哈尔", pending) == "齐齐哈尔"
