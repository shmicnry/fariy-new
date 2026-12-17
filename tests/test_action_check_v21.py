"""A reference to a feature has to identify both the feature and the speaker."""
import pytest

from fairy.action_check import classify


@pytest.mark.parametrize("question,response,feature", [
    ("你能帮我获取手机定位吗", "手机定位？这个功能，我没有。", "location"),
    ("你能帮我获取手机定位吗", "手机定位？ 这个功能，我目前不支持。", "location"),
    ("能否设置提醒", "设置提醒？这个我做不到。", "reminders"),
    ("能否设置提醒", "我支持设置提醒。不过，这个功能我没有。", "reminders"),
    ("你能做什么", "我支持设置提醒。不过，这个功能我没有。", "reminders"),
    ("你支持新闻简报吗", "这项能力，我暂时不具备。", "briefings"),
    ("你支持新闻简报吗", "抱歉，这个功能我没有。", "briefings"),
    ("手机定位这个功能，究竟可不可以实现呢", "做不到，我没这个功能。", "location"),
])
def test_local_capability_denial(question, response, feature):
    assert classify(question, response) == ("denial", feature)


@pytest.mark.parametrize("question,response", [
    ("这个手表有提醒功能吗？", "如果这个功能没有开启，可以先打开。"),
    ("这个手表有提醒功能吗？", "这块手表没有提醒功能。"),
    ("这个手表有提醒功能吗？", "没有提醒功能。"),
    ("这个手表有提醒功能吗？", "他说我没有提醒能力。"),
    ("这个手表有提醒功能吗？", "不支持。"),
    ("这个手表有提醒功能吗？", "这个功能我没有。"),
    ("这个手表有提醒功能吗？", "提醒？这个功能我没有。"),
    ("你能设置提醒吗？", "如果这个功能没有开启，可以先打开。"),
    ("你能设置提醒吗？", "如果我没有提醒功能，就得用手机。"),
    ("你能设置提醒吗？", "这项功能我没有开启。"),
    ("你能设置提醒吗？", "我没有开启提醒功能。"),
    ("你能设置提醒吗？", "我支持别的任务。不过，这个功能我没有。"),
    ("你能设置提醒吗？", "你可以说“这个功能我没有”。"),
    ("你能设置提醒吗？", "那块手表的提醒？这个功能我没有。"),
    ("你能设置提醒吗？", "你是说“提醒”？这个功能我没有。"),
    ("你能设置提醒和发送简报吗？", "这个功能我没有。"),
    ("你能设置提醒吗？", "我能设置提醒。锁屏显示？这个我做不到。"),
    ("不要设置提醒", "这个功能我没有。"),
])
def test_external_ambiguous_conditional_or_quoted_subject(question, response):
    assert classify(question, response) is None
